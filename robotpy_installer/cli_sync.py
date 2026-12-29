import argparse
import inspect
import logging
import os
import pathlib
import subprocess
import sys
import tempfile
import typing as T

from packaging.version import Version

from .utils import handle_cli_error, yesno


from .installer import RobotpyInstaller
from . import pyproject

logger = logging.getLogger("sync")


class Sync:
    """
    Downloads SystemCore requirements and installs requirements locally

    The project requirements are determined by reading pyproject.toml. An
    example pyproject.toml is:

        [tool.robotpy]

        # Version of robotpy this project depends on
        # Set to "ignored" to install only requires (components are ignored)
        robotpy_version = "{robotpy_version}"

        # Which optional RobotPy components should be installed?
        # -> equivalent to `pip install robotpy[component1, ...]
        components = []

        # Other pip packages to install, such as vendor packages (each element
        # is equivalent to a line in requirements.txt)
        requires = []

    If no pyproject.toml exists, a default is created using the current robotpy
    package version.

    On Windows, sync waits for pip in CI (CI=true or CI=1) or when input or
    output is redirected. Use --no-upgrade-project to skip the upgrade prompt.

    You must be connected to the internet for this to work.
    """

    def __init__(self, parser: argparse.ArgumentParser):
        parser.add_argument(
            "--user",
            "-u",
            default=False,
            action="store_true",
            help="Use `pip install --user` to install packages",
        )

        parser.add_argument(
            "--use-certifi",
            action="store_true",
            default=False,
            help="Use SSL certificates from certifi",
        )

        parser.add_argument(
            "--no-install",
            action="store_true",
            default=False,
            help="Do not install any packages",
        )

        parser.add_argument(
            "--no-upgrade-project",
            action="store_true",
            default=False,
            help="Do not check to see if the project can be upgraded",
        )

        parser.add_argument(
            "--find-links",
            help="Tell pip to search a specified URL or a local directory",
            type=pathlib.Path,
        )

    @handle_cli_error
    def run(
        self,
        project_path: pathlib.Path,
        main_file: pathlib.Path,
        find_links: T.Optional[pathlib.Path],
        no_install: bool,
        no_upgrade_project: bool,
        user: bool,
        use_certifi: bool,
    ):
        if not main_file.exists():
            print(
                f"ERROR: is this a robot project? {main_file} does not exist",
                file=sys.stderr,
            )
            return 1

        installer = RobotpyInstaller()

        # parse pyproject.toml to determine the requirements
        project = pyproject.load(project_path, write_if_missing=True)
        logger.info(
            "RobotPy version in `pyproject.toml` is '%s'",
            project.robotpy_version or "ignored",
        )

        if project.robotpy_version is not None:
            # Check for upgrade
            if not no_upgrade_project:
                latest_robotpy_version = installer.get_pypi_version(
                    "robotpy", use_certifi
                )
                logger.info("Latest version of RobotPy is '%s'", latest_robotpy_version)
                if project.robotpy_version < latest_robotpy_version:
                    msg = f"Update robotpy_version in `pyproject.toml` to {latest_robotpy_version}?"
                    if yesno(msg):
                        pyproject.set_robotpy_version(
                            project_path, latest_robotpy_version
                        )
                        project.robotpy_version = latest_robotpy_version

            # Get the local version and don't accidentally downgrade them
            try:
                local_robotpy_version = Version(pyproject.robotpy_installed_version())
                if project.robotpy_version < local_robotpy_version:
                    logger.warning(
                        "pyproject.toml robotpy version is older than currently installed version"
                    )
                    print()
                    msg = (
                        f"Version currently installed: {local_robotpy_version}\n"
                        f"Version in `pyproject.toml`: {project.robotpy_version}\n"
                        "- Should we downgrade robotpy?"
                    )
                    if not yesno(msg):
                        print(
                            "Please update your pyproject.toml with the desired version of robotpy"
                        )
                        return False
            except pyproject.NoRobotpyError:
                pass

        installer.python_runtime = project.python_runtime
        install_reqs = project.get_install_reqs()
        packages = list(map(str, install_reqs))
        direct_url_packages = [str(req) for req in install_reqs if req.url is not None]

        logger.info("Robot project requirements:")
        for package in packages:
            logger.info("- %s", package)

        #
        # First, download requirements for SystemCore
        #

        logger.info("Downloading Python for SystemCore")
        installer.download_python(use_certifi)

        if not packages:
            logger.info("No Python packages to download or install")
            return

        logger.info("Downloading SystemCore python packages")
        installer.pip_download(
            no_deps=False,
            pre=False,
            requirements=[],
            packages=packages,
            find_links=find_links,
        )

        if direct_url_packages:
            logger.info("Building wheels for direct URL requirements")
            installer.pip_wheel(
                no_deps=True,
                pre=False,
                requirements=[],
                packages=direct_url_packages,
                find_links=find_links,
            )

        #
        # Local requirement installation
        #
        if not no_install:
            logger.info("Installing requirements in local python interpreter")

            pip_args = [
                sys.executable,
                "-m",
                "pip",
                "--disable-pip-version-check",
                "install",
            ]
            if user:
                pip_args.append("--user")
            pip_args.extend(packages)

            # POSIX systems are easy, just execv and we're done
            if sys.platform != "win32":
                os.execv(sys.executable, pip_args)

            # A CI job must wait for pip and see its exit code in the same step.
            in_ci = os.environ.get("CI", "").lower() in ("true", "1")
            # Windows can report NUL as a terminal even with captured output.
            interactive = all(
                s is not None and s.isatty() for s in (sys.stdin, sys.stdout)
            )
            if in_ci or not interactive:
                return subprocess.run(pip_args).returncode

            # Interactive Windows installs use a separate console so we can
            # exit and release files that pip may need to replace.
            with tempfile.NamedTemporaryFile("w", delete=False, suffix=".py") as fp:
                fp.write(inspect.cleandoc(f"""
                        import os, subprocess
                        subprocess.run({pip_args!r})
                        print()
                        input("Install complete, press enter to continue")
                        os.unlink(__file__)
                    """))

            print("pip is launching in a new window to complete the installation")
            subprocess.Popen(
                [sys.executable, fp.name], creationflags=subprocess.CREATE_NEW_CONSOLE
            )
