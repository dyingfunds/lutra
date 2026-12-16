"""Inspecting files in the working directory."""

from pathlib import Path

import pytest

from lutra.config import Config
from lutra.prompt import build
from lutra.sysinfo import SysInfo
from lutra.theme import load as load_theme
from lutra.tools import TOOLS, Executor


class ShareUI:
    def __init__(self, answers):
        self.answers = list(answers)
        self.asked, self.notes = [], []

    def ask_share(self, question, folder=None):
        self.asked.append((question, folder))
        return self.answers.pop(0) if self.answers else "no"

    def note(self, text):
        self.notes.append(text)


@pytest.fixture
def project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("\n".join(f"line {i}" for i in range(1, 501)))
    (tmp_path / "README.md").write_text("# hi\n")
    (tmp_path / ".env").write_text("DB_HOST=localhost\nexport STRIPE=whatever123\n")
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    (tmp_path / "app.log").write_text("\n".join(f"log {i}" for i in range(1, 1001)))
    return tmp_path


def ex(project, answers=("yes",)):
    ui = ShareUI(answers)
    return Executor(ui, Config(), cwd=project), ui


def test_list_directory_defaults_to_cwd(project):
    e, _ = ex(project)
    out = e.run("list_directory", "{}")
    assert "src/" in out and "README.md" in out and ".env" in out
    assert "node_modules/  (not expanded)" in out
    assert "app.py" not in out  # depth 1
    assert "app.py" in e.run("list_directory", '{"depth": 2}')


def test_relative_read_gives_numbered_head_and_ranges(project):
    e, ui = ex(project, ["yes", "yes"])
    out = e.run("read_file", '{"path": "src/app.py"}')
    assert "lines 1-200 of 500" in out and "    1  line 1" in out and "line 201" not in out
    out = e.run("read_file", '{"path": "src/app.py", "start_line": 450, "lines": 10}')
    assert "lines 450-459 of 500" in out and "line 459" in out and "line 460" not in out
    assert ui.asked[0][0].startswith("Share ./src/app.py")


def test_small_file_comes_whole(project):
    e, _ = ex(project)
    out = e.run("read_file", '{"path": "README.md"}')
    assert "(1 lines)" in out and "# hi" in out


def test_logs_come_from_the_end(project):
    e, _ = ex(project)
    out = e.run("read_file", '{"path": "app.log"}')
    assert "log 1000" in out and "log 500\n" not in out


def test_env_values_are_all_hidden(project):
    e, _ = ex(project)
    out = e.run("read_file", '{"path": ".env"}')
    assert "DB_HOST=" in out and "localhost" not in out and "whatever123" not in out


def test_allow_all_in_folder_stops_asking_only_inside_it(project, tmp_path_factory):
    e, ui = ex(project, ["all"])
    e.run("read_file", '{"path": "README.md"}')
    assert ui.asked[0][1] == "."
    e.run("read_file", '{"path": "src/app.py"}')
    assert len(ui.asked) == 1 and any("sharing ./src/app.py" in n for n in ui.notes)
    outside = tmp_path_factory.mktemp("other") / "x.txt"
    outside.write_text("x")
    assert "declined" in e.run("read_file", f'{{"path": "{outside}"}}')
    assert len(ui.asked) == 2 and ui.asked[1][1] is None  # no folder option outside cwd


def test_no_folder_option_in_home(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / "f.txt").write_text("x")
    e, ui = ex(tmp_path, ["no"])
    e.run("read_file", '{"path": "f.txt"}')
    assert ui.asked[0][1] is None


def test_declined_file_is_not_sent(project):
    e, _ = ex(project, ["no"])
    out = e.run("read_file", '{"path": "README.md"}')
    assert "declined" in out and "# hi" not in out


def test_cwd_is_in_prompt_after_shared_prefix():
    info = SysInfo("Arch Linux", "arch", "arch", "", "pacman", "", "systemd", "6.12")
    a, b = build(load_theme(), info, "/home/a"), build(load_theme(), info, "/home/b")
    assert a.endswith("Working directory: /home/a")
    assert a.rsplit("\n", 1)[0] == b.rsplit("\n", 1)[0]


def test_tool_names():
    assert [t["function"]["name"] for t in TOOLS] == [
        "get_system_info", "list_directory", "read_file", "search_packages", "propose_command"]
