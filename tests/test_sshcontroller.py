import io
import socket
import threading
from concurrent.futures import ThreadPoolExecutor

import paramiko
import pytest

from robotpy_installer.errors import SshExecError
from robotpy_installer.sshcontroller import SshController


class FakeSSHServer(paramiko.ServerInterface):
    def __init__(self, executor):
        self.executor = executor
        self.command_futures = []
        self.files = {}
        self.directories = []

    def check_auth_password(self, username, password):
        if (username, password) == ("admin", "test"):
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        # Paramiko needs its transport thread free to receive stdin.
        future = self.executor.submit(self.run_command, channel, command)
        self.command_futures.append(future)
        return True

    def run_command(self, channel, command):
        channel.settimeout(5)
        try:
            status = 0
            if command == b"cat":
                with channel.makefile("rb") as stdin:
                    channel.sendall(stdin.read())
            elif command == b"exit 7":
                status = 7
            elif command == b"report":
                channel.sendall(b"output\n")
                channel.sendall_stderr(b"warning\n")
            else:
                raise AssertionError(f"Unexpected command: {command!r}")
            channel.send_exit_status(status)
            channel.shutdown_write()
        except Exception:
            channel.close()
            raise


class Upload(paramiko.SFTPHandle):
    def __init__(self):
        super().__init__()
        self.data = bytearray()

    def write(self, offset, data):
        self.data[offset : offset + len(data)] = data
        return paramiko.SFTP_OK


class FakeSFTPServer(paramiko.SFTPServerInterface):
    def __init__(self, server):
        super().__init__(server)
        self.server = server

    def mkdir(self, path, attr):
        self.server.directories.append(path)
        return paramiko.SFTP_OK

    def open(self, path, flags, attr):
        handle = Upload()
        self.server.files[path] = handle.data
        return handle

    def stat(self, path):
        if path not in self.server.files:
            return paramiko.SFTP_NO_SUCH_FILE
        attr = paramiko.SFTPAttributes()
        attr.st_size = len(self.server.files[path])
        return attr


@pytest.fixture
def ssh():
    client_sock, server_sock = socket.socketpair()
    with client_sock, server_sock, ThreadPoolExecutor(max_workers=1) as executor:
        server = FakeSSHServer(executor)
        with paramiko.Transport(server_sock) as transport:
            transport.add_server_key(paramiko.ECDSAKey.generate())
            transport.set_subsystem_handler("sftp", paramiko.SFTPServer, FakeSFTPServer)
            transport.start_server(event=threading.Event(), server=server)
            controller = SshController("robot", "admin", "test", conn=client_sock)
            with controller:
                yield controller, server
            for future in server.command_futures:
                future.result(timeout=5)


def test_exec_cmd_combines_and_prints_output(ssh, capsys):
    controller, _ = ssh
    result = controller.exec_cmd("report", get_output=True, print_output=True)

    assert result.returncode == 0
    assert result.stdout == "output\nwarning\n"
    assert capsys.readouterr().out == result.stdout


def test_exec_cmd_stdin(ssh):
    controller, _ = ssh
    result = controller.exec_cmd(
        "cat", stdin=b"hello\nrobot", get_output=True, check=True
    )

    assert result.stdout == "hello\nrobot"


def test_exec_cmd_failure(ssh):
    controller, _ = ssh
    result = controller.exec_cmd("exit 7")
    assert result.returncode == 7
    assert result.stdout is None

    with pytest.raises(SshExecError) as exc:
        controller.exec_cmd("exit 7", check=True)
    assert exc.value.retval == 7


def test_sftp_fp(ssh):
    controller, server = ssh
    assert not controller.sftp_remote_file_exists("/deploy.json")
    controller.sftp_fp(io.BytesIO(b"{}"), "/deploy.json")

    assert controller.sftp_remote_file_exists("/deploy.json")
    assert server.files["/deploy.json"] == b"{}"


def test_sftp_directory(ssh, tmp_path):
    controller, server = ssh
    source = tmp_path / "py_new"
    (source / "data").mkdir(parents=True)
    (source / "robot.py").write_bytes(b"print('robot')")
    (source / "data" / "file.bin").write_bytes(b"\x00\xff")

    controller.sftp(source, "/home/lvuser")

    assert server.directories == ["/home/lvuser/py_new", "/home/lvuser/py_new/data"]
    assert server.files == {
        "/home/lvuser/py_new/robot.py": b"print('robot')",
        "/home/lvuser/py_new/data/file.bin": b"\x00\xff",
    }
