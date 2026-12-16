import pytest

from lutra import sysinfo
from lutra.sysinfo import detect_family, detect_init, detect_pkg_manager, parse_os_release

OS_RELEASE = {
    "gentoo": ('NAME=Gentoo\nID=gentoo\nPRETTY_NAME="Gentoo Linux"\nVERSION_ID="2.17"\n', "gentoo", "emerge"),
    "void": ('NAME="Void"\nID="void"\nPRETTY_NAME="Void Linux"\n', "void", "xbps"),
    "arch": ('NAME="Arch Linux"\nPRETTY_NAME="Arch Linux"\nID=arch\nBUILD_ID=rolling\n', "arch", "pacman"),
    "manjaro": ('NAME="Manjaro Linux"\nID=manjaro\nID_LIKE=arch\n', "arch", "pacman"),
    "endeavouros": ('NAME="EndeavourOS"\nID="endeavouros"\nID_LIKE="arch"\n', "arch", "pacman"),
    "debian": ('PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nID=debian\nVERSION_ID="13"\n', "debian", "apt"),
    "ubuntu": ('NAME="Ubuntu"\nID=ubuntu\nID_LIKE=debian\nVERSION_ID="24.04"\n', "debian", "apt"),
    "mint": ('NAME="Linux Mint"\nID=linuxmint\nID_LIKE="ubuntu debian"\nVERSION_ID="22"\n', "debian", "apt"),
    "pop": ('NAME="Pop!_OS"\nID=pop\nID_LIKE="ubuntu debian"\n', "debian", "apt"),
}


@pytest.mark.parametrize("name", OS_RELEASE)
def test_family_and_package_manager(name):
    text, family, pm = OS_RELEASE[name]
    osr = parse_os_release(text)
    assert detect_family(osr) == family
    assert detect_pkg_manager(family, which=lambda _: None) == pm


def test_parse_handles_quotes_comments_and_junk():
    osr = parse_os_release('# comment\n\nNAME="Linux Mint"\nVERSION="22 (Wilma)"\nbroken line\nID=linuxmint\n')
    assert osr == {"NAME": "Linux Mint", "VERSION": "22 (Wilma)", "ID": "linuxmint"}


def test_unknown_distro_falls_back_to_installed_binary():
    osr = parse_os_release("ID=fedora\nID_LIKE=rhel\n")
    assert detect_family(osr) == "unknown"
    assert detect_pkg_manager("unknown", which=lambda b: "/usr/bin/dnf" if b == "dnf" else None) == "dnf"


@pytest.mark.parametrize("comm,paths,expected", [
    ("systemd", set(), "systemd"),
    ("init", {"/run/systemd/system"}, "systemd"),
    ("runit", set(), "runit"),                 # Void
    ("init", {"/run/openrc"}, "openrc"),       # Gentoo with sysvinit + OpenRC
    ("openrc-init", set(), "openrc"),
    ("s6-svscan", set(), "s6"),
    ("dinit", set(), "dinit"),
    ("", set(), "unknown"),
])
def test_init_detection(comm, paths, expected):
    assert detect_init(comm, exists=lambda p: p in paths) == expected


def test_cache_is_used_and_refreshable(tmp_path, monkeypatch):
    calls = []
    real = sysinfo.detect

    def counting():
        calls.append(1)
        return real()

    monkeypatch.setattr(sysinfo, "detect", counting)
    cache = tmp_path / "sysinfo.json"
    first = sysinfo.get(cache_path=cache)
    second = sysinfo.get(cache_path=cache)
    assert first == second and len(calls) == 1
    sysinfo.get(refresh=True, cache_path=cache)
    assert len(calls) == 2


def test_corrupt_cache_is_ignored(tmp_path):
    cache = tmp_path / "sysinfo.json"
    cache.write_text("{not json")
    assert sysinfo.get(cache_path=cache).kernel
