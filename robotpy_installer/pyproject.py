import dataclasses
from importlib.metadata import metadata, PackageNotFoundError
import inspect
import pathlib
import typing
from urllib.parse import urlparse

from packaging.requirements import Requirement
from packaging.version import Version, InvalidVersion
import tomli
import tomlkit

from . import installer
from . import pypackages
from .pypackages import Packages, Env
from .errors import Error
from .python_runtime import DEFAULT_RUNTIME, PYTHON_314, PYTHON_315, PythonRuntime


class PyprojectError(Error):
    pass


class NoRobotpyError(PyprojectError):
    pass


class UnsupportedRobotpyVersion(PyprojectError):
    pass


def toml_path(project_path: pathlib.Path):
    return project_path / "pyproject.toml"


def gitignore_path(project_path: pathlib.Path):
    return project_path / ".gitignore"


@dataclasses.dataclass
class RobotPyProjectToml:
    """
    The results of parsing a ``pyproject.toml`` file in a RobotPy project. This
    only parses fields that matter for deploy/install (TODO: this probably
    should live in a single unified place?)

    .. code-block:: toml

        [tool.robotpy]

        # equivalent to `robotpy==2024.0.0b4`
        robotpy_version = "2024.0.0b4"

        # equivalent to `robotpy[cscore, ...]`
        components = ["cscore"]

        # Other pip installable requirement lines
        requires = [
        "numpy"
        ]

    """

    #: Version of robotpy that is depended on, or None when configured as "ignored"
    robotpy_version: typing.Optional[Version]

    python_version: typing.Optional[str] = None

    #: Additional gitignore-style deployment exclusions
    deploy_exclude: typing.List[str] = dataclasses.field(default_factory=list)

    @property
    def python_runtime(self) -> PythonRuntime:
        if self.robotpy_version is not None:
            return (
                PYTHON_314
                if self.robotpy_version < Version("2027.0.0a8")
                else PYTHON_315
            )
        return PYTHON_314 if self.python_version == "3.14" else PYTHON_315

    components: typing.List[str] = dataclasses.field(default_factory=list)

    #: Requirement for the robotpy meta package, unless explicitly ignored
    @property
    def robotpy_requires(self) -> typing.Optional[Requirement]:
        if self.robotpy_version is None:
            return None
        if self.components:
            components = f"[{','.join(self.components)}]"
        else:
            components = ""
        return Requirement(f"robotpy{components}=={self.robotpy_version}")

    #: User's custom requirements
    requires: typing.List[Requirement] = dataclasses.field(default_factory=list)

    def are_requirements_met(
        self,
        packages: Packages,
        env: Env,
        extra_resolver: pypackages.ExtraResolver,
    ) -> typing.Tuple[bool, typing.List[str]]:
        """
        Determines if the set of packages meets the requirements specified by
        this project
        """
        reqs = self.get_install_reqs()
        if self.robotpy_version is not None:
            # Extra requirements from the extra resolver
            reqs.extend(extra_resolver(reqs[0], env))

        return pypackages.are_requirements_met(reqs, packages, env)

    def are_local_requirements_met(
        self,
    ) -> typing.Tuple[bool, typing.List[str]]:
        """
        Determines if the locally installed packages meets the requirements
        specified by this project
        """

        return self.are_requirements_met(
            pypackages.get_local_packages(), {}, pypackages.extra_resolver_local
        )

    def get_install_reqs(self) -> typing.List[Requirement]:
        robotpy_req = self.robotpy_requires
        if robotpy_req is None:
            return self.requires.copy()
        return [robotpy_req] + self.requires

    def get_install_list(self) -> typing.List[str]:
        return list(map(str, self.get_install_reqs()))

    def get_deploy_list(self, cached_packages: Packages) -> typing.List[str]:
        deploy_list = []
        for req in self.get_install_reqs():
            if req.url is not None:
                deploy_list.append(
                    str(pypackages.get_cache_req_download_path(req, cached_packages))
                )
            else:
                deploy_list.append(str(req))
        return deploy_list


def robotpy_installed_version() -> str:
    # this is a bit weird because this project doesn't depend on robotpy, it's
    # the other way around.. but oh well?
    try:
        return metadata("robotpy")["Version"]
    except PackageNotFoundError:
        raise NoRobotpyError(
            "cannot infer default robotpy package version: robotpy package not installed "
            "(do `pip install robotpy` or create a pyproject.toml)"
        ) from None


def write_default_gitignore(project_path: pathlib.Path):
    """
    Using the current environment, write a basic .gitignore file

    :param project_path: Path to robot project
    """

    ignore_content = inspect.cleandoc("""
    # Log file
    *.log

    ### Linux ###
    *~

    # temporary files which can be created if a process still has a handle open of a deleted file
    .fuse_hidden*

    # KDE directory preferences
    .directory

    # Linux trash folder which might appear on any partition or disk
    .Trash-*

    # .nfs files are created when an open file is removed but is still being accessed
    .nfs*

    ### macOS ###
    # General
    .DS_Store
    .AppleDouble
    .LSOverride

    # Icon must end with two \r
    Icon

    # Thumbnails
    ._*

    # Files that might appear in the root of a volume
    .DocumentRevisions-V100
    .fseventsd
    .Spotlight-V100
    .TemporaryItems
    .Trashes
    .VolumeIcon.icns
    .com.apple.timemachine.donotpresent

    # Directories potentially created on remote AFP share
    .AppleDB
    .AppleDesktop
    Network Trash Folder
    Temporary Items
    .apdisk

    ### VisualStudioCode ###
    .vscode/*
    !.vscode/settings.json
    !.vscode/tasks.json
    !.vscode/launch.json
    !.vscode/extensions.json

    ### Windows ###
    # Windows thumbnail cache files
    Thumbs.db
    ehthumbs.db
    ehthumbs_vista.db

    # Dump file
    *.stackdump

    # Folder config file
    [Dd]esktop.ini

    # Recycle Bin used on file shares
    $RECYCLE.BIN/

    # IntelliJ
    .idea/
    out/

    # Fleet
    .fleet

    # Simulation GUI and other tools window save file
    networktables.json
    simgui.json
    *-window.json

    # Simulation data log directory
    logs/

    # Folder that has CTRE Phoenix Sim device config storage
    ctre_sim/

    # clangd
    /.cache
    compile_commands.json

    # Eclipse generated file for annotation processors
    .factorypath

    # Byte-compiled / optimized / DLL files
    __pycache__/
    *.py[cod]
    *$py.class

    # Distribution / packaging
    .Python
    build/
    develop-eggs/
    dist/
    downloads/
    eggs/
    .eggs/
    lib/
    lib64/
    parts/
    sdist/
    var/
    wheels/
    share/python-wheels/
    *.egg-info/
    .installed.cfg
    *.egg
    MANIFEST

    # PyInstaller
    #  Usually these files are written by a python script from a template
    #  before PyInstaller builds the exe, so as to inject date/other infos into it.
    *.manifest
    *.spec

    # Installer logs
    pip-log.txt
    pip-delete-this-directory.txt

    # Unit test / coverage reports
    htmlcov/
    .tox/
    .nox/
    .coverage
    .coverage.*
    .cache
    nosetests.xml
    coverage.xml
    *.cover
    *.py,cover
    .hypothesis/
    .pytest_cache/
    cover/

    # Translations
    *.mo
    *.pot

    # Django stuff:
    local_settings.py
    db.sqlite3
    db.sqlite3-journal

    # Flask stuff:
    instance/
    .webassets-cache

    # Scrapy stuff:
    .scrapy

    # Sphinx documentation
    docs/_build/

    # PyBuilder
    .pybuilder/
    target/

    # Jupyter Notebook
    .ipynb_checkpoints

    # IPython
    profile_default/
    ipython_config.py

    # pyenv (Not Enabled by Default)
    #  .python-version

    # pdm
    .pdm.toml
    .pdm-python
    .pdm-build/

    # PEP 582; used by e.g. github.com/David-OConnor/pyflow and github.com/pdm-project/pdm
    __pypackages__/

    # Celery stuff
    celerybeat-schedule
    celerybeat.pid

    # SageMath parsed files
    *.sage.py

    # Environments
    .env
    .venv
    env/
    venv/
    ENV/
    env.bak/
    venv.bak/

    # Spyder project settings
    .spyderproject
    .spyproject

    # Rope project settings
    .ropeproject

    # mkdocs documentation
    /site

    # mypy
    .mypy_cache/
    .dmypy.json
    dmypy.json

    # Pyre type checker
    .pyre/

    # pytype static type analyzer
    .pytype/

    # Cython debug symbols
    cython_debug/

    # PyPI configuration file
    .pypirc
        """)

    ignore_content += "\n"

    with open(gitignore_path(project_path), "w") as fp:
        fp.write(ignore_content)


def write_default_pyproject(
    project_path: pathlib.Path,
    robotpy_version: typing.Optional[str] = None,
) -> bool:
    """
    Add the default RobotPy configuration unless it is already present.

    :param project_path: Path to robot project
    :returns: Whether the file was changed
    """
    path = toml_path(project_path)
    existing = ""
    if path.exists():
        try:
            existing = path.read_text(encoding="utf-8")
            tool = tomli.loads(existing).get("tool", {})
        except (UnicodeDecodeError, tomli.TOMLDecodeError) as e:
            raise PyprojectError(f"Cannot read {path}: {e}") from e
        if isinstance(tool, dict) and "robotpy" in tool:
            return False

    if robotpy_version is None:
        robotpy_version = robotpy_installed_version()

    try:
        provides_extra = metadata("robotpy").get_all("Provides-Extra")
    except PackageNotFoundError:
        provides_extra = []

    if not provides_extra:
        extras = ""
    else:
        extras = "    #" + "\n    # ".join(
            f'"{extra}",' for extra in sorted(provides_extra)
        )

    content = inspect.cleandoc(f"""
            
            #
            # Use this configuration file to control what RobotPy packages are installed
            # on your SystemCore
            #

            [tool.robotpy]

            # Version of robotpy this project depends on
            robotpy_version = "{robotpy_version}"
            
            # Which optional robotpy components should be installed?
            # -> equivalent to `pip install robotpy[extra1, ...]
            components = [
            ##EXTRAS##
            ]

            # Other pip packages to install, such as vendor packages (each element
            # is equivalent to a line in requirements.txt)
            requires = []

        """)

    content += "\n"
    content = content.replace("##EXTRAS##", extras)

    if existing:
        content = ("\n" if existing.endswith("\n") else "\n\n") + content
        # An inline tool table, for example, cannot be extended in TOML.
        try:
            tomli.loads(existing + content)
        except tomli.TOMLDecodeError as e:
            raise PyprojectError(f"Cannot add [tool.robotpy] to {path}: {e}") from e

    with path.open("a", encoding="utf-8") as fp:
        fp.write(content)
    return True


def load(
    project_path: pathlib.Path,
    *,
    write_if_missing: bool = False,
    default_if_missing=False,
) -> RobotPyProjectToml:
    """
    Reads a pyproject.toml file for a RobotPy project. Raises FileNotFoundError
    if the file isn't present

    :param project_path: Path to robot project
    """

    pyproject_path = toml_path(project_path)
    if not pyproject_path.exists():
        if default_if_missing:
            return RobotPyProjectToml(
                robotpy_version=Version(robotpy_installed_version())
            )
        if write_if_missing:
            write_default_pyproject(project_path)

    with open(pyproject_path, "rb") as fp:
        data = tomli.load(fp)

    return _load(str(pyproject_path), data, base_path=project_path)


def _parse_deploy_exclude(
    robotpy_data: typing.Dict[str, typing.Any],
) -> typing.List[str]:
    patterns = robotpy_data.get("deploy_exclude", [])
    if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
        raise PyprojectError("tool.robotpy.deploy_exclude must be a list of strings")
    return patterns


def deploy_exclude_for_project(project_path: pathlib.Path) -> typing.List[str]:
    """Read exclusions without requiring package settings (for --no-install)."""
    path = toml_path(project_path)
    if not path.exists():
        return []
    with path.open("rb") as fp:
        data = tomli.load(fp)
    return _parse_deploy_exclude(data.get("tool", {}).get("robotpy", {}))


def runtime_for_project(project_path: pathlib.Path) -> PythonRuntime:
    """Select a runtime for standalone commands without creating a project."""
    path = toml_path(project_path)
    if not path.exists():
        return DEFAULT_RUNTIME
    with path.open("rb") as fp:
        data = tomli.load(fp)
    if "robotpy" not in data.get("tool", {}):
        return DEFAULT_RUNTIME
    return _load(str(path), data, base_path=project_path).python_runtime


def loads(content: str, base_path: typing.Optional[pathlib.Path] = None):
    data = tomli.loads(content)
    return _load("<string>", data, base_path=base_path)


def _resolve_relative_file_url(req: Requirement, base_path: pathlib.Path) -> None:
    """Resolve a relative ``file://`` URL in a requirement to an absolute path.

    Relative ``file://`` URLs (e.g. ``file://../lib/bread``) are not usable by
    pip: ``urlparse`` interprets the first path segment as the netloc, and pip
    rejects any non-empty, non-localhost netloc as a non-local file URI. Even
    when the URL parses cleanly, pip resolves relative paths against its own
    working directory, which is generally not the project directory.

    We rewrite such URLs to absolute ``file://`` URLs rooted at ``base_path``,
    so a ``requires`` entry like ``bread @ file://../../lib/bread`` in
    ``pyproject.toml`` works the same way a path dependency does in a normal
    Python project.
    """
    if not req.url:
        return

    parsed = urlparse(req.url)
    if parsed.scheme != "file":
        return

    # If the first segment of a relative path ended up as the netloc
    # (e.g. ``file://../lib`` → netloc=``..``, path=``/lib``), recover the
    # original path by recombining. A netloc of "localhost" is the one
    # well-defined case where we want to keep it stripped.
    if parsed.netloc and parsed.netloc != "localhost":
        raw_path = parsed.netloc + parsed.path
    else:
        raw_path = parsed.path

    if raw_path.startswith("/"):
        return

    abs_path = (base_path / raw_path).resolve()
    req.url = abs_path.as_uri()


def _load(
    pyproject_path: str,
    data: typing.Dict[str, typing.Any],
    *,
    base_path: typing.Optional[pathlib.Path] = None,
) -> RobotPyProjectToml:
    try:
        robotpy_data = data["tool"]["robotpy"]
        if not isinstance(robotpy_data, dict):
            raise KeyError()
    except KeyError:
        raise PyprojectError(
            f"{pyproject_path} must have [tool.robotpy] section"
        ) from None

    try:
        version = robotpy_data["robotpy_version"]
        robotpy_version = None if version == "ignored" else Version(version)
    except KeyError:
        raise PyprojectError(
            f"{pyproject_path} missing required tools.robotpy.robotpy_version"
        ) from None
    except InvalidVersion:
        raise PyprojectError(
            f"{pyproject_path}: tools.robotpy.robotpy_version is not a valid version"
        ) from None

    python_version = robotpy_data.get("python_version")
    if "python_version" in robotpy_data:
        if robotpy_version is not None:
            raise PyprojectError(
                'python_version is only allowed when robotpy_version = "ignored"'
            )
        if python_version not in ("3.14", "3.15"):
            raise PyprojectError('python_version must be "3.14" or "3.15"')

    supported_year = int(installer._WPILIB_YEAR)
    if robotpy_version is not None and robotpy_version.major != supported_year:
        msg = (
            f"Only RobotPy {supported_year}.x is supported by this version "
            f"of robotpy-installer ({pyproject_path} has {robotpy_version})"
        )
        raise UnsupportedRobotpyVersion(msg)

    if "robotpy_extras" in robotpy_data:
        raise PyprojectError(
            "'robotpy_extras' has been replaced with 'components', see the documentation for details"
        )

    components_any = robotpy_data.get("components")
    if isinstance(components_any, list):
        components = list(map(str, components_any))
    elif not components_any:
        components = []
    else:
        components = [str(components_any)]

    requires_any = robotpy_data.get("requires")
    if isinstance(requires_any, list):
        requires = []
        for req in requires_any:
            requires.append(Requirement(req))
    elif requires_any:
        requires = [Requirement(str(requires_any))]
    else:
        requires = []

    if base_path is not None:
        for req in requires:
            _resolve_relative_file_url(req, base_path)

    return RobotPyProjectToml(
        robotpy_version=robotpy_version,
        python_version=python_version,
        deploy_exclude=_parse_deploy_exclude(robotpy_data),
        components=components,
        requires=requires,
    )


def set_robotpy_version(project_path: pathlib.Path, version: Version):
    pyproject_path = toml_path(project_path)
    with open(pyproject_path) as fp:
        data = tomlkit.parse(fp.read())

    try:
        data["tool"]["robotpy"]["robotpy_version"] = str(version)  # type: ignore
    except Exception as e:
        raise ValueError("`pyproject.toml` is not valid") from e

    rawdata = tomlkit.dumps(data)

    with open(pyproject_path, "w") as fp:
        fp.write(rawdata)
