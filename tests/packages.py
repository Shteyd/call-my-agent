"""Compare wheel and sdist payloads with the corresponding reviewed source archive."""

import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

SIP = {"sip/build.sh", "sip/Makefile", "sip/desk.cpp"}


def verify(archive: Path, folder: Path) -> None:
    with zipfile.ZipFile(archive) as source:
        assert source.testzip() is None
        assert len(source.namelist()) == len(set(source.namelist()))
        files = {name.split("/", 1)[1]: source.read(name) for name in source.namelist()}
    for name, data in files.items():
        if name == "docs/phone.jpg":
            assert data.startswith(b"\xff\xd8\xff"), name
        else:
            assert Path(name).suffix.lower() not in {".woff2", ".woff", ".ttf", ".otf"}, name
            assert b"\0" not in data, name
            data.decode("utf-8")
    version = tomllib.loads(files["pyproject.toml"].decode())["project"]["version"]
    package = f"call_my_agent-{version}"
    shared = {k: v for k, v in files.items() if k.startswith("call_my_agent/")}
    expected = shared | {
        name: files[name] for name in SIP | {"LICENSE", "pyproject.toml", "README.md", ".gitignore"}
    }
    with tarfile.open(folder / f"{package}.tar.gz") as sdist:
        assert len(sdist.getmembers()) == len(expected) + 1
        for item in sdist:
            assert item.isfile() and item.name.startswith(package + "/"), item.name
            name = item.name.removeprefix(package + "/")
            if name != "PKG-INFO":
                assert name in expected, name
                assert sdist.extractfile(item).read() == expected.pop(name), name
        assert not expected, sorted(expected)

    info = f"{package}.dist-info/"
    expected = shared | {name.replace("sip/", "call_my_agent/_sip/"): files[name] for name in SIP}
    expected[info + "licenses/LICENSE"] = files["LICENSE"]
    metadata = {info + name for name in ("RECORD", "WHEEL", "METADATA", "entry_points.txt")}
    with zipfile.ZipFile(folder / f"{package}-py3-none-any.whl") as wheel:
        assert wheel.testzip() is None
        assert len(wheel.namelist()) == len(set(wheel.namelist()))
        assert set(wheel.namelist()) == set(expected) | metadata
        for name, data in expected.items():
            assert wheel.read(name) == data, name
        assert b"License-Expression: MIT" in wheel.read(info + "METADATA")
    print(f"Source zip, sdist, wheel and licenses match for {version}")


if __name__ == "__main__":
    verify(Path(sys.argv[1]), Path(sys.argv[2]))
