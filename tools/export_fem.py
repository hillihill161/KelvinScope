"""仅为四层试片获取本机 EDA 层数据。只对全新临时副本启动会话。"""

import base64
import json
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

from editor import cli
from fem_coupon import DEST, ROOT


@contextmanager
def session(file=None):
    old = {s["sessionId"] for s in cli("session", "list")}
    result = cli(
        "open", "--headless", "true", *(["--path", file.as_posix()] if file else [])
    )
    sid = result["sessionId"]
    if sid in old:
        raise RuntimeError("非新建会话")
    try:
        s = next(item for item in cli("session", "list") if item["sessionId"] == sid)
        if s["origin"] != "cli" or (file and Path(s["path"]).resolve() != file):
            raise RuntimeError("会话身份不符")
        yield sid
    finally:
        closed = cli("session", "close", "--session", sid, "--destroy")
        print(closed)
        if closed["status"] != "closed":
            raise RuntimeError("会话未正常关闭")


def run():
    target = ROOT / "outputs/fem/evidence"
    target.mkdir(exist_ok=True, parents=True)
    print(cli("doctor"), cli("mode", "query"))
    with session() as sid:
        status = cli("doctor")
        print(status)
        if not status["connected"] or not status["versionMatch"]:
            raise RuntimeError("桥接未就绪")
        location = Path(
            cli(
                "invoke",
                "--session",
                sid,
                "--code",
                "return await eda.sys_FileSystem.getProjectsPaths()",
            )[0]
        )
    with tempfile.TemporaryDirectory(dir=location, prefix="ks-l4-") as td:
        root = shutil.copytree(DEST, Path(td), dirs_exist_ok=True)
        file = (
            next(root.glob("*.eprj3")).rename(root / (root.name + ".eprj3")).resolve()
        )
        ids = json.loads(file.read_bytes())["profile"]["pcbs"]
        uid = next(i for i, item in ids.items() if item["title"] == "L4-Test")
        checked = cli(
            "format", "validate", "--file", (root / "pcb/L4-Test.epcb2").as_posix()
        )
        if not checked["ok"]:
            raise ValueError(checked["problems"])
        with session(file) as sid:
            start = (
                (ROOT / "tools/editor.js").read_text("utf8").split("const read =")[0]
            )
            end = (
                (ROOT / "tools/editor.js")
                .read_text("utf8")
                .split("const file=await")[1]
                .split("return {id,components")[0]
            )
            script = (
                start
                + """
const nets=await eda.pcb_Net.getAllNetsName();
const counts={};
for (const t of ['Via','Pad','Line','Arc','Fill'])counts[t]=(await eda['pcb_Primitive'+t].getAll()).length;
const file=await"""
                + end
                + "return {id,counts,nets,zip};"
            )
            r = cli(
                "invoke",
                "--session",
                sid,
                "--timeout",
                "120000",
                "--args",
                json.dumps({"uuid": uid, "path": file.as_posix()}),
                "--code",
                script,
            )
            if r["id"] != uid or not r["nets"]:
                raise RuntimeError("读回对象有误")
            gerber = target / "L4-Gerber.zip"
            gerber.write_bytes(base64.b64decode(r.pop("zip"), validate=True))
            with zipfile.ZipFile(gerber) as z:
                if z.testzip() is not None:
                    raise ValueError("制造包损坏")
                print(z.namelist())
            print(r)
            (target / "editor.json").write_text(
                json.dumps({**r, "doctor": status}, indent=2), "utf8"
            )


if __name__ == "__main__":
    run()
