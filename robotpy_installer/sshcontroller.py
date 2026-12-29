import getpass
import io
import logging
import re
import os
import shutil
import subprocess
from os.path import exists, join, expanduser, split as splitpath
from pathlib import Path, PurePath, PurePosixPath
import shlex
import socket
import sys
import threading
import typing


import paramiko

from .errors import SshExecError, Error
from .robotfinder import RobotFinder
from .utils import _resolve_addr

from . import wpilib_preferences

logger = logging.getLogger("robotpy.installer")


class SuppressKeyPolicy(paramiko.MissingHostKeyPolicy):
    def missing_host_key(self, client, hostname, key):
        return


class SshExecResult(typing.NamedTuple):
    returncode: int
    stdout: typing.Optional[str]


_ControllerT = typing.TypeVar("_ControllerT", bound="ControllerProtocol")


class ControllerProtocol(typing.Protocol):
    username: str
    password: str
    hostname: str
    is_local: bool

    def __enter__(self: _ControllerT) -> _ControllerT: ...

    def __exit__(self, *args): ...

    def exec_cmd(
        self,
        cmd: str,
        *,
        check: bool = False,
        get_output: bool = False,
        print_output: bool = False,
        stdin: typing.Optional[bytes] = None,
    ) -> SshExecResult: ...

    def exec_bash(
        self,
        /,
        *commands: str,
        bash_opts: str = "e",
        check: bool = False,
        get_output: bool = False,
        print_output: bool = False,
    ) -> SshExecResult: ...

    def check_output(self, cmd: str, *, print_output: bool = False) -> str: ...

    def sftp(self, local_path, remote_path, mkdir=True): ...

    def sftp_fp(self, fp, remote_path): ...

    def sftp_remote_file_exists(self, remote_path) -> bool: ...

    def cache_listen(self) -> int: ...

    def cache_accept(self): ...

    def cache_close(self): ...


class SshController:
    is_local = False

    """
    Use this to execute commands on a roboRIO in a cross platform manner

    ::

        with SshController(hostname, username, password) as controller:
            controller.exec_cmd("cat /etc/lsb-release", print_output=True)

    """

    def __init__(
        self,
        hostname: str,
        username: str,
        password: str,
        conn: typing.Optional[socket.socket] = None,
    ):
        self.username = username
        self.password = password
        self.hostname = hostname
        self.conn = conn

        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(SuppressKeyPolicy)

    def __enter__(self):
        self.client.connect(
            self.hostname,
            username=self.username,
            password=self.password,
            allow_agent=False,
            look_for_keys=False,
            sock=self.conn,
        )
        return self

    def __exit__(self, *args):
        self.client.close()

    def exec_cmd(
        self,
        cmd: str,
        *,
        check: bool = False,
        get_output: bool = False,
        print_output: bool = False,
        stdin: typing.Optional[bytes] = None,
    ) -> SshExecResult:
        output = None
        buffer = io.StringIO()

        transport = self.client.get_transport()
        assert transport is not None

        logger.debug("Executing '%s' check=%s has_stdin=%s", cmd, check, bool(stdin))

        with transport.open_session() as channel:
            channel.set_combine_stderr(True)
            channel.exec_command(cmd)

            stdin_th = None
            stdin_ok = False
            if stdin is not None:
                cstdin = channel.makefile_stdin("wb", -1)

                def _stdin_writer():
                    try:
                        cstdin.write(stdin)
                        cstdin.close()

                        nonlocal stdin_ok
                        stdin_ok = True
                    except Exception:
                        logger.exception("writing to stdin failed")

                stdin_th = threading.Thread(target=_stdin_writer)
                stdin_th.start()

            with channel.makefile("r") as stdout:
                for line in stdout:
                    if get_output:
                        buffer.write(line)
                    if print_output:
                        try:
                            print(line, end="")
                        except UnicodeEncodeError:
                            eline = line.encode(
                                sys.stdout.encoding, "backslashreplace"
                            ).decode(sys.stdout.encoding)
                            print(eline, end="")

            if stdin_th is not None:
                stdin_th.join()

            retval = channel.recv_exit_status()

            if stdin_th and not stdin_ok:
                raise SshExecError(f"Command '{cmd}' failed to write to stdin", retval)

        if check and retval != 0:
            raise SshExecError(
                "Command '%s' returned non-zero error status %s" % (cmd, retval),
                retval,
            )
        elif get_output:
            output = buffer.getvalue()

        return SshExecResult(retval, output)

    def exec_bash(
        self,
        /,
        *commands: str,
        bash_opts: str = "e",
        check: bool = False,
        get_output: bool = False,
        print_output: bool = False,
    ) -> SshExecResult:
        """
        Executes a single giant shell command and returns the result
        """

        parts = ["/bin/bash"]
        if bash_opts:
            parts.append(f"-{bash_opts}")
        parts.append("-c")

        parts.append(";".join(c for c in commands))
        cmd = shlex.join(parts)
        return self.exec_cmd(
            cmd, check=check, get_output=get_output, print_output=print_output
        )

    def check_output(self, cmd: str, *, print_output: bool = False) -> str:
        result = self.exec_cmd(
            cmd,
            check=True,
            get_output=True,
            print_output=print_output,
        )
        assert result.stdout is not None
        return result.stdout

    def sftp(self, local_path, remote_path, mkdir=True):
        # from https://gist.github.com/johnfink8/2190472
        oldcwd = os.getcwd()
        sftp = self.client.open_sftp()
        try:
            remote_path = PurePosixPath(remote_path)
            parent, child = splitpath(local_path)
            os.chdir(parent)
            for d, _, files in os.walk(child):
                d = PurePath(d)
                try:
                    remote_dir = remote_path / d
                    print("make", remote_dir)
                    if not mkdir:
                        # skip first mkdir
                        mkdir = True
                    else:
                        sftp.mkdir(str(remote_dir))
                except:
                    raise
                for fname in files:
                    local_fname = d / fname
                    remote_fname = remote_dir / fname
                    print(local_fname.relative_to(child), "->", remote_fname)
                    sftp.put(str(local_fname), str(remote_fname))
        finally:
            os.chdir(oldcwd)
            sftp.close()

    def sftp_fp(self, fp, remote_path):
        sftp = self.client.open_sftp()
        try:
            sftp.putfo(fp, remote_path)
        finally:
            sftp.close()

    def sftp_remote_file_exists(self, remote_path) -> bool:
        sftp = self.client.open_sftp()
        try:
            sftp.stat(remote_path)
            return True
        except Exception:
            return False
        finally:
            sftp.close()

    def cache_listen(self) -> int:
        transport = self.client.get_transport()
        assert transport is not None
        return transport.request_port_forward("", 0)

    def cache_accept(self):
        transport = self.client.get_transport()
        assert transport is not None
        return transport.accept()

    def cache_close(self):
        pass


_LOCAL_ENV_ALLOWLIST = frozenset(
    {
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "LC_ALL",
    }
)
_LOCAL_ENV_PATH = "/bin:/sbin:/usr/bin:/usr/sbin"


class LocalController:
    """
    Executes installer operations on the current machine using the same API
    surface as SshController.
    """

    is_local = True

    def __init__(self):
        self.username = getpass.getuser()
        self.password = ""
        self.hostname = "localhost"
        self._cache_socket: typing.Optional[socket.socket] = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def exec_cmd(
        self,
        cmd: str,
        *,
        check: bool = False,
        get_output: bool = False,
        print_output: bool = False,
        stdin: typing.Optional[bytes] = None,
    ) -> SshExecResult:
        logger.debug(
            "Executing local '%s' check=%s has_stdin=%s", cmd, check, bool(stdin)
        )

        env = {k: v for k, v in os.environ.items() if k in _LOCAL_ENV_ALLOWLIST}
        env["PATH"] = _LOCAL_ENV_PATH

        proc = subprocess.run(
            cmd,
            shell=True,
            input=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
        )

        stdout = proc.stdout.decode(errors="backslashreplace")
        if print_output:
            print(stdout, end="")

        if check and proc.returncode != 0:
            raise SshExecError(
                "Command '%s' returned non-zero error status %s"
                % (cmd, proc.returncode),
                proc.returncode,
            )

        return SshExecResult(proc.returncode, stdout if get_output else None)

    def exec_bash(
        self,
        /,
        *commands: str,
        bash_opts: str = "e",
        check: bool = False,
        get_output: bool = False,
        print_output: bool = False,
    ) -> SshExecResult:
        parts = ["/bin/bash"]
        if bash_opts:
            parts.append(f"-{bash_opts}")
        parts.append("-c")
        parts.append(";".join(c for c in commands))
        cmd = shlex.join(parts)
        return self.exec_cmd(
            cmd, check=check, get_output=get_output, print_output=print_output
        )

    def check_output(self, cmd: str, *, print_output: bool = False) -> str:
        result = self.exec_cmd(
            cmd,
            check=True,
            get_output=True,
            print_output=print_output,
        )
        assert result.stdout is not None
        return result.stdout

    def sftp(self, local_path, remote_path, mkdir=True):
        local_path = Path(local_path)
        remote_path = Path(remote_path)
        destination = remote_path / local_path.name

        if mkdir:
            destination.mkdir(parents=True, exist_ok=True)

        for root, dirs, files in os.walk(local_path):
            root_path = Path(root)
            relative_root = root_path.relative_to(local_path)
            destination_root = destination / relative_root
            destination_root.mkdir(parents=True, exist_ok=True)

            for fname in files:
                local_fname = root_path / fname
                remote_fname = destination_root / fname
                print(local_fname.relative_to(local_path), "->", remote_fname)
                shutil.copy2(local_fname, remote_fname)

    def sftp_fp(self, fp, remote_path):
        remote_path = Path(remote_path)
        remote_path.parent.mkdir(parents=True, exist_ok=True)
        with open(remote_path, "wb") as out:
            shutil.copyfileobj(fp, out)

    def sftp_remote_file_exists(self, remote_path) -> bool:
        return Path(remote_path).exists()

    def cache_listen(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        self._cache_socket = sock
        return sock.getsockname()[1]

    def cache_accept(self):
        assert self._cache_socket is not None
        conn, _ = self._cache_socket.accept()
        return conn

    def cache_close(self):
        sock = self._cache_socket
        if sock is not None:
            self._cache_socket = None
            try:
                with socket.create_connection(sock.getsockname(), timeout=0.1):
                    pass
            except OSError:
                pass
            sock.close()


def ssh_from_cfg(
    project_path: Path,
    main_file: Path,
    username: str,
    password: str,
    robot_or_team: typing.Union[None, str, int] = None,
    no_resolve=False,
):
    try:
        prefs = wpilib_preferences.load(project_path)
        dirty = False
    except FileNotFoundError:
        prefs = wpilib_preferences.WPILibPreferencesJson()
        dirty = True

    if robot_or_team is not None:
        if isinstance(robot_or_team, int):
            prefs.teamNumber = robot_or_team
        else:
            prefs.robotHostname = robot_or_team

    if prefs.teamNumber is None and prefs.robotHostname is None:
        dirty = True

        print("Robot setup (hit enter for default value):")
        response = ""
        while not response:
            response = input("Team number or robot hostname: ")

        try:
            prefs.teamNumber = int(response)
        except ValueError:
            prefs.robotHostname = response

    if dirty:
        # Only write preferences file if this is a robot project
        if main_file.exists():
            prefs.write(project_path)
        else:
            logger.info(
                "-> not saving robot preferences as this isn't a robot project directory"
            )

    team: typing.Optional[int] = prefs.teamNumber
    hostname: typing.Optional[str] = prefs.robotHostname

    # Prefer a hostname if specified
    if hostname:
        # see if an ssh alias exists
        try:
            with open(join(expanduser("~"), ".ssh", "config")) as fp:
                hn = hostname.lower()
                for line in fp:
                    if re.match(r"\s*host\s+%s\s*" % hn, line.lower()):
                        no_resolve = True
                        break
        except Exception:
            pass

        # Attempt to convert it to a team number, which allows users to
        # benefit from the robot finder
        try:
            team = int(hostname.strip())
        except ValueError:
            if not no_resolve:
                hostmod = hostname.lower().strip()
                m = re.search(r"10.(\d+).(\d+).2", hostmod)
                if m:
                    team = int(m.group(1)) * 100 + int(m.group(2))
                    hostname = None
                else:
                    m = re.match(r"roborio-(\d+)-frc(?:\.(?:local|lan))?$", hostmod)
                    if m:
                        team = int(m.group(1))
                        hostname = None
        else:
            hostname = None

    conn = None

    assert team is not None or hostname is not None

    if hostname is not None:
        if no_resolve:
            conn_hostname = hostname
        else:
            conn_hostname = _resolve_addr(hostname)
    elif team is not None:
        logger.info("Finding robot for team %s", team)
        finder = RobotFinder(
            ("10.%d.%d.2" % (team // 100, team % 100), False),
            ("robot.local", True),
            ("172.28.0.1", False),  # USB
            ("172.30.0.1", False),  # WiFi
        )
        answer = finder.find()
        if not answer:
            raise Error("Could not find team %s robot" % team)

        no_resolve = True
        conn_hostname, conn = answer
    else:
        raise Error("internal logic error")

    logger.info("Connecting to robot via SSH at %s", conn_hostname)

    return SshController(conn_hostname, username, password, conn)
