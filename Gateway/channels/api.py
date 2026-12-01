"""Channel 接入门面 —— 把一个 channel 挂进 session 的单点入口。

对标 Agent/api.py(create_agent)、Tools/api.py(create_tools)：组合根不再需要
知道 attach → 入站绑定 → 答案/确认回送 → 文件发送器 → start 这串装配步骤，
一次 wire_channel 全部完成：

    from Gateway.channels.api import wire_channel

    ch = wire_channel(session, "qqbot", "qq_main", {"app_id": ...})

channel-specific 的扩展注入（如 HaruNet 的 floor gate / state provider）
不属于本门面，由组合根在 wire 之后自行追加。
"""

import logging
from pathlib import Path

from Gateway.channels.registry import create_channel

logger = logging.getLogger(__name__)

_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"


def write_env_var(key: str, value: str) -> None:
    """行级写入仓库根 .env（保留其他行），供 channel 的凭据/密码写回。"""
    lines = (_ENV_PATH.read_text(encoding="utf-8").splitlines()
             if _ENV_PATH.exists() else [])
    out, found = [], False
    for ln in lines:
        if ln.strip().startswith(key + "="):
            out.append(f"{key}={value}")
            found = True
        else:
            out.append(ln)
    if not found:
        out.append(f"{key}={value}")
    _ENV_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")


def wire_channel(session, channel_type: str, channel_id: str,
                 params: dict | None = None, *, transport=None):
    """创建并把一个 channel 装配到 session，返回装配好的实例。

    步骤：create → attach → bind(入站) → 凭据写回(.env) → 答案回送 →
    确认回送 → SendFile 发送器注册 → start。单步 start 失败只记日志，
    不阻断其余装配（与旧组合根行为一致）。

    Args:
        session: AgentSession（鸭子类型：attach_channel / enqueue / channels）
        transport: 可选出站传输函数（TUI 的 JSON-RPC write_json 经此注入，
            仅 TUI channel 使用）
    """
    params = dict(params or {})
    if transport is not None:
        params["transport"] = transport
    ch = create_channel(channel_type, channel_id, params)

    session.attach_channel(ch)
    ch.bind(session.enqueue)

    # 凭据/密码写回 .env 的能力（qqbot set_credentials 等）
    if hasattr(ch, "set_env_writer"):
        ch.set_env_writer(write_env_var)

    # AskUser 答案回送（channel 文本/按钮作答 → question_manager 放行工具线程）
    from Tools.question_manager import question_manager
    ch.bind_answer(
        lambda rid, ans, _resolve=question_manager.resolve: _resolve(rid, ans))

    # 高危命令确认（channel 按钮/文本作答 → confirmation_manager 放行/拒绝）
    from Tools.confirmation_manager import confirmation_manager
    ch.bind_confirm(
        lambda cid, ok, _resolve=confirmation_manager.resolve: _resolve(cid, ok))

    # SendFile 工具接线：有 "file" 能力的 channel 注册为该 type 的发送器
    if "file" in ch.capabilities:
        from Tools.builtin import channel_tools

        def _sender(path_or_url, caption="", _ch=ch, channel_id=None,
                    file_type=None):
            if channel_id and _ch.channel_id != channel_id:
                return False, f"channel_id 不匹配（本实例 {_ch.channel_id}）"
            ok = _ch.send_file(path_or_url, caption, force_type=file_type)
            return ok, ("已受理发送" if ok else
                        "发送失败（无活跃会话/文件不存在/超 5MB）")

        channel_tools.register_channel_sender(ch.channel_type, _sender)

    try:
        ch.start()
    except Exception as e:
        logger.error("channel %s start failed: %s", ch, e)

    logger.info("channel wired: %s#%s → session %s",
                channel_type, channel_id, getattr(session, "session_id", "?"))
    return ch
