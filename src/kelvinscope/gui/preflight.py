"""当前工况的只读端口预检，不建网格或求解。"""


def _model(board, cfg):
    """与 solve_board 相同的四个模型入口，停在端口和铜域解析之后。"""
    if cfg.get("engine") == "differential":
        from ..dc.sampling import build

        build(board, cfg)
    elif "channels" in cfg or "cases_a" in cfg:
        from ..dc.response import response_domain, response_options

        response_options(cfg)
        response_domain(board, cfg)
    elif "stackup" in cfg or cfg.get("engine") == "fem":
        from ..dc.stack import make_model

        make_model(board, cfg)
    else:
        from ..dc.model import domain

        domain(board, cfg)


def check_ports(board, config, contact="主接触"):
    """以当前工况和精确铜面执行模型原有门禁，保留 DCError 定位上下文。"""
    location = f"工况 · {board['name']} · {contact}"

    def result(status, code, message):
        return {
            "status": status,
            "code": code,
            "message": message,
            "location": location,
        }

    if board["blocked"]:
        return result("BLOCKED", "BLOCKED", "板级检查已阻断，端口未核验")
    if not config:
        return result("NEEDS_REVIEW", "MISSING", "请指定工况及端口")

    from shapely import GEOSException

    from ..dc.model import DCError

    try:
        cfg = dict(config)
        opt = cfg.pop("optimization", {})
        if contact != "主接触":
            from ..dc.optimization import variants

            cfg = dict(variants(cfg, opt))[contact]
        if cfg.get("net"):
            location += f" · 网络 {cfg['net']}"
        if "input_sha256" in cfg and (
            not cfg["input_sha256"] or cfg["input_sha256"] != board.get("input_sha256")
        ):
            raise DCError(
                "INPUT_CHANGED", "端口核对记录与当前工程摘要不一致，请重新识别"
            )
        _model(board, cfg)
    except DCError as exc:
        detail = exc.detail
        if detail.get("channel"):
            location += " · 通道 " + detail["channel"]
        cause = detail.get("cause", detail)
        for key in ("selector", "port", "islands", "edge_mm", "id", "layer"):
            if key in cause:
                location += f" · {key} {cause[key]}"
        review = exc.code in ("MISSING", "CONFIG", "PARAMETER")
        return result(
            "NEEDS_REVIEW" if review else "BLOCKED", exc.code, detail["message"]
        )
    except (
        GEOSException,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        ArithmeticError,
    ) as exc:
        return result("NEEDS_REVIEW", "REVIEW", f"端口证据不足，需复核 · {exc}")
    return result("PASS", "PORTS", "当前模型的端口与对应导电区已核对")
