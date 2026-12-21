"""只模拟本地编辑器和制造层数据，实际复制、签发、回读和 GUI 任务均走正式代码。"""

import base64
import io
import json
import time
import zipfile
from pathlib import Path

from kelvinscope.parser import read_project
from kelvinscope.proof import EDA_VERSION, source_fills


class EditorStub:
    def __init__(self, root, fault=""):
        self.root = Path(root).resolve()
        self.fault = fault
        self.active = {}
        self.calls = []
        self.writes = 0
        self.missing_row = None

    def cli(self, *args, **kwargs):
        self.calls.append(args)
        if args == ("doctor",):
            return {
                "connected": True,
                "versionMatch": True,
                "bridgeVersion": EDA_VERSION,
            }
        if args == ("mode", "query"):
            return {"mode": "OFFLINE"}
        if args == ("session", "list"):
            return list(self.active.values())
        if args[0] == "open":
            sid = str(len(self.calls))
            path = args[-1] if "--path" in args else None
            if path:
                assert Path(path).resolve().parent.parent == self.root
                assert Path(path).parent.name.startswith("ks-verify-")
            self.active[sid] = {
                "sessionId": sid,
                "status": "ready",
                "origin": "cli",
                "headless": True,
                "path": path,
            }
            return self.active[sid]
        if args[:2] == ("session", "close"):
            self.active.pop(args[3])
            return {"status": "closed"}
        assert args[0] == "invoke" and args[2] in self.active
        if "--code" in args:
            return {"client": True, "version": "4.1.126", "root": [str(self.root)]}
        assert (
            kwargs["raw"]
            and Path(args[-1]).is_file()
            and Path(args[-1]).name == "revalidation.js"
        )
        payload = json.loads(args[args.index("--args") + 1])
        assert payload["path"] == self.active[args[2]]["path"]
        entry = Path(payload["path"])
        uid = payload["uuid"]

        def fills():
            doc = read_project(entry)[1]["PCB", uid]
            return [
                {"parent": k, **v}
                for k, v in source_fills(doc, allow_missing=True).items()
            ]

        result = {
            "project": {"uuid": "stub-project"},
            "board": {"uuid": uid, "parentProjectUuid": "stub-project"},
        }
        if payload["rebuild"] is True:
            self.writes += 1
            if self.fault == "timeout":
                raise RuntimeError("模拟超时")
            before = fills()
            if self.fault == "cancel":
                time.sleep(0.6)
            if self.fault not in ("same", "empty"):
                pcb = next((entry.parent / "pcb").glob("*.epcb2"))
                # 模拟编辑器落盘后改写缓存记录的序列化形式。
                rows = pcb.read_text("utf8").splitlines()
                if self.missing_row:
                    rows[-1] += "|"
                    rows.append(self.missing_row)
                for i, line in enumerate(rows):
                    h, data = line.removesuffix("|").split("||")
                    if json.loads(h)["type"] == "POURED":
                        rows[i] = (
                            h
                            + "||"
                            + json.dumps(json.loads(data), separators=(",", ":"))
                            + ("|" if line.endswith("|") else "")
                        )
                pcb.write_text("\n".join(rows), "utf8", newline="\n")
            result.update(
                before=before,
                rebuilt=[] if self.fault == "empty" else fills(),
                save=self.fault != "save",
            )
        elif payload["rebuild"] == "inspect":
            result.update(reloaded=fills())
        else:
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as z:
                z.writestr("stub.GTL", "fixture")
            result.update(
                reloaded=[] if self.fault == "reopen" else fills(),
                drc=self.fault != "drc",
                b64=base64.b64encode(data.getvalue()).decode(),
            )
        return {"ok": True, "value": result}

    def compare_cam(self, project, docs, doc, files):
        assert files == {"stub.GTL": b"fixture"}
        if self.fault == "gerber":
            raise ValueError("第 1 层 Gerber 对称差超限")
        return {
            "stack": [1, 2],
            "units": dict.fromkeys(source_fills(doc), 1),
            "drills": {"count": 0, "xor_ratio": 0.001 if self.fault == "drill" else 0},
            "endpoints": 2,
            "layers": {
                k: {
                    "metal": {"xor_ratio": 0.001 if self.fault == "metal" else 0},
                    "pours": {"xor_ratio": 0},
                    "regions": 1,
                    "cam_regions": 1,
                    "unmatched": 0,
                    "plated_contacts": 0,
                    "endpoint_contacts": 2 if k == "1" else 0,
                }
                for k in ("1", "2")
            },
        }
