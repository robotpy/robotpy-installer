from unittest.mock import MagicMock

import pytest

from robotpy_installer import robot_utils
from robotpy_installer.errors import SshExecError
from robotpy_installer.installer import InstallerException, RobotpyInstaller


@pytest.fixture
def robot(tmp_path):
    installer = RobotpyInstaller(cache_root=tmp_path)
    ssh = MagicMock(username=robot_utils.ssh_username)

    def connect(**kwargs):
        return installer.connect_to_robot(
            project_path=tmp_path,
            main_file=tmp_path / "robot.py",
            ssh=ssh,
            log_usage=False,
            **kwargs,
        )

    return ssh, connect


@pytest.mark.parametrize(
    "release",
    ["limelightosr-2027.1.0-beta-release\n", "2027.1.42\r\n", "2027.1-beta"],
)
def test_compatible_image(robot, release):
    ssh, connect = robot
    ssh.check_output.return_value = release
    with connect():
        ssh.check_output.assert_called_once_with("cat /etc/release.txt")


@pytest.mark.parametrize("release", ["2027.0.0", "limelightosr-2027.10.0", "2028.1.0"])
def test_incompatible_image(robot, release):
    ssh, connect = robot
    ssh.check_output.return_value = release
    with pytest.raises(InstallerException) as exc, connect():
        pytest.fail("connection yielded before image validation")
    assert release in str(exc.value)
    assert "2027.1.x" in str(exc.value)
    assert "--ignore-image-version" in str(exc.value)


@pytest.mark.parametrize("release", ["", "limelightosr-unknown", "2027.1.0 extra"])
def test_malformed_image(robot, release):
    ssh, connect = robot
    ssh.check_output.return_value = release
    with pytest.raises(InstallerException, match="/etc/release.txt"), connect():
        pytest.fail("accepted malformed release")


def test_ignore_skips_read_only_for_current_connection(robot):
    ssh, connect = robot
    ssh.check_output.side_effect = SshExecError("not found", 1)
    with connect(ignore_image_version=True):
        ssh.check_output.assert_not_called()
    with pytest.raises(InstallerException, match="/etc/release.txt"), connect():
        pytest.fail("accepted unreadable release")
