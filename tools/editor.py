"""可选本机复核。只操作临时完整副本，在 KelvinScope 下启动。"""

import base64
import hashlib
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from tools.paths import private_root

out = private_root() / "KelvinScope/outputs/evidence"


def cli(*args, raw=False):
    r = subprocess.run(
        ["lceda-pro.exe", *args], capture_output=True, timeout=150, check=False
    )
    data = json.loads(r.stdout)
    if r.returncode or not data.get("ok"):
        if raw:
            return data
        raise RuntimeError(data)
    return data if raw else data["value"]


def save(name, obj):
    (out / name).write_text(
        json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8"
    )


def run(mode="all"):
    out.mkdir(parents=True, exist_ok=True)
    doctor = cli("doctor")
    assert doctor["connected"] and doctor["versionMatch"]
    print(doctor, cli("mode", "query"))
    busy = {
        s["sessionId"] for s in cli("session", "list") if s.get("status") != "closed"
    }

    def session(path=None):
        args = ["open", "--headless", "true"]
        if path:
            args += ["--path", path.as_posix()]
        s = cli(*args)
        sid = s["sessionId"]
        if sid in busy:
            raise RuntimeError("非新会话")
        return sid

    def close(sid):
        reply = cli("session", "close", "--session", sid, "--destroy")
        print(reply)
        assert reply["status"] == "closed"

    sid = session()
    try:
        root = Path(
            cli(
                "invoke",
                "--session",
                sid,
                "--code",
                "return await eda.sys_FileSystem.getProjectsPaths()",
            )[0]
        )
    finally:
        close(sid)
    source = next((private_root() / "outputs/EDA-test").glob("ICE-BREATH-*"))
    if mode == "coupon":
        source = next((private_root() / "outputs/EDA-test/KelvinScope").glob("ICE-*"))
    for name in ["coupon"] if mode == "coupon" else ["original", "bottom"]:
        with tempfile.TemporaryDirectory(dir=root, prefix="ks-check-") as tmp:
            copy = shutil.copytree(source, Path(tmp), dirs_exist_ok=True)
            entry = next(copy.glob("*.eprj3")).resolve()
            entry = entry.rename(copy / (copy.name + ".eprj3"))
            uid = next(iter(json.loads(entry.read_bytes())["profile"]["pcbs"]))
            pcb = next(copy.glob("pcb/*.epcb2"))
            if name == "coupon":
                from coupon import modify

                pcb = next(copy.glob("pcb/K01*.epcb2"))
                modify(pcb)
            if name == "bottom":
                rows = pcb.read_text(encoding="utf8").splitlines()
                for i, row in enumerate(rows):
                    if row.startswith('{"type":"COMPONENT"'):
                        head, b = row.split("||", 1)
                        v = json.loads(b.removesuffix("|"))
                        v.update(layerId=2, angle=37)
                        rows[i] = (
                            head
                            + "||"
                            + json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                            + "|"
                        )
                pcb.write_text("\n".join(rows), encoding="utf8", newline="\n")
            check = cli("format", "validate", "--file", pcb.as_posix())
            save(name + "-format.json", check)
            print(name, check["summary"])
            if not check["ok"]:
                raise RuntimeError(check["problems"][:2])
            sha = hashlib.sha256(pcb.read_bytes()).hexdigest()
            sid = session(entry)
            try:
                context = next(
                    s for s in cli("session", "list") if s["sessionId"] == sid
                )
                assert (
                    context["origin"] == "cli"
                    and Path(context["path"]).resolve() == entry
                )
                result = cli(
                    "invoke",
                    "--session",
                    sid,
                    "--timeout",
                    "120000",
                    "--args",
                    json.dumps({"uuid": uid, "path": entry.as_posix()}),
                    "--code-file",
                    "tools/editor.js",
                )
                assert result["id"] == uid and (
                    result["components"] or name == "coupon"
                )
                target = out / (name + "-Gerber.zip")
                target.write_bytes(base64.b64decode(result.pop("zip"), validate=True))
                with zipfile.ZipFile(target) as z:
                    assert z.testzip() is None
                    print(z.namelist()[:4])
                save(name + "-eda.json", dict(doctor=doctor, sha256=sha, **result))
                print(
                    name,
                    len(result["components"]),
                    result["components"][:1],
                    result["pours"],
                )
            finally:
                close(sid)


if __name__ == "__main__":
    import sys

    run(*sys.argv[1:])
