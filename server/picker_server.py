"""Model Picker MCP server (stdio, JSON-RPC 2.0, Python stdlib only).

Backs the "Model Picker" sidebar panel.

DATA SOURCE (verified against ZCode 4.2.1 by inspecting the running renderer):

  <ZCODE_DATA_BASE_DIR>/.zcode/v2/provider_config.json

  ZCode resolves its data directory from the ZCODE_DATA_BASE_DIR environment
  variable. When it is set, <base>/.zcode is the live data root;
  ~/.zcode is only the fallback for a default install and is frequently a
  stale leftover after the user moved the data directory.

  The live file has this shape (schemaVersion 1):

    {
      "schemaVersion": 1,
      "config": {
        "providerOrder": [<providerId>, ...],
        "providerConfigRules": { "providerRules": [ {providerId, providerName, config} ] },
        "modelConfigRules": { "providerModelRules": [...], "manualProviderModelRules": [...] }
      }
    }

  rule.config = {
    "group":  "standard-personal" | "zai-family" | "bigmodel-family",
    "access": { "type": "api-key", "apiKey": "..." },
    "api":    { "type": "openai-chat-completions", "baseUrl": "https://..." },
    "personalModelIds": [modelId, ...],
    "modelOrder":       [modelId, ...]   # must mirror personalModelIds
  }

  NOTE: config.json is a different file with a completely different schema
  (provider.<id>.models as an object). The settings UI renders provider_config.json,
  so everything here targets that file.

Writes are atomic (temp + os.replace) and keep a .bak snapshot.
"""

import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

SERVER_NAME = "model-picker"
SERVER_VERSION = "0.6.0"
UI_URI = "ui://model-picker/panel.html"
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
PANEL_FILE = PLUGIN_ROOT / "ui" / "panel.html"

# icon_server_tls.py sits beside this file; make it importable when the host
# runs the script by absolute path.
_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

HOME = Path(os.path.expanduser("~"))


def data_root() -> Path:
    """The .zcode directory ZCode actually uses."""
    base = (os.environ.get("ZCODE_DATA_BASE_DIR") or "").strip()
    if base:
        cand = Path(base) / ".zcode"
        if cand.exists():
            return cand
    return HOME / ".zcode"


def default_config_path() -> Path:
    return data_root() / "v2" / "provider_config.json"


DEFAULT_CONFIG = default_config_path()

# kind/group enums mirrored from the renderer schema.
API_TYPES = [
    "openai-chat-completions",
    "openai-responses",
    "anthropic-messages",
    "google-interactions",
    "google-generative-ai",
]
PROVIDER_GROUPS = ["standard-personal", "zai-family", "bigmodel-family"]


def log(msg: str) -> None:
    sys.stderr.write(f"[model-picker] {msg}\n")
    sys.stderr.flush()


def config_path() -> Path:
    env = os.environ.get("ZCODE_PROVIDER_FILE")
    return Path(env) if env else DEFAULT_CONFIG


def load_config() -> dict:
    p = config_path()
    if not p.exists():
        raise RuntimeError(f"ZCode provider config not found: {p}")
    with p.open("r", encoding="utf-8") as f:
        return json.load(f)


def provider_rules(cfg: dict) -> list:
    try:
        return cfg["config"]["providerConfigRules"]["providerRules"]
    except (KeyError, TypeError):
        raise RuntimeError("unexpected provider_config.json shape")


def find_rule(cfg: dict, provider_id: str) -> dict:
    for r in provider_rules(cfg):
        if r.get("providerId") == provider_id:
            return r
    raise RuntimeError(f"provider not found: {provider_id}")


def _id_key(rule: dict) -> str:
    return str(rule.get("providerId") or "")


def models_of(rule: dict) -> list:
    return list(rule.get("config", {}).get("personalModelIds") or [])


def _sync_order(rule: dict, models: list) -> None:
    """modelOrder must mirror personalModelIds or the host shows nothing."""
    rule.setdefault("config", {})["personalModelIds"] = models
    rule["config"]["modelOrder"] = list(models)


def _atomic_write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    if path.exists():
        shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# tools
# --------------------------------------------------------------------------


def tool_list_providers(_args: dict) -> dict:
    cfg = load_config()
    out = []
    for r in provider_rules(cfg):
        c = r.get("config") or {}
        api = c.get("api") or {}
        access = c.get("access") or {}
        out.append(
            {
                "providerId": r.get("providerId"),
                "providerName": r.get("providerName") or r.get("providerId"),
                "baseUrl": api.get("baseUrl") or "",
                "apiType": api.get("type") or "",
                "hasKey": bool(access.get("apiKey")),
                "modelCount": len(c.get("personalModelIds") or []),
            }
        )
    return {
        "providers": out,
        "configPath": str(config_path()),
        "dataRoot": str(data_root()),
    }


# Several upstream gateways sit behind a WAF that rejects Python's default
# User-Agent ("Python-urllib/3.x") with a bare 403 even when the API key is
# valid. Presenting a normal HTTP client UA avoids that false negative.
USER_AGENT = "model-picker/1.0 (+zcode)"

# Cloudflare's managed challenge serves this title to non-browser clients.
CF_CHALLENGE_MARKER = "Just a moment"


def _http_json(url: str, api_key: str, timeout: int = 20) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def tool_fetch_models(args: dict) -> dict:
    provider_id = str(args.get("providerId") or "").strip()
    if not provider_id:
        raise RuntimeError("providerId is required")

    cfg = load_config()
    rule = find_rule(cfg, provider_id)
    c = rule.get("config") or {}
    base = ((c.get("api") or {}).get("baseUrl") or "").rstrip("/")
    key = (c.get("access") or {}).get("apiKey") or ""
    if not base:
        raise RuntimeError(f"provider {provider_id} has no baseUrl")
    if not key:
        raise RuntimeError(
            f"{provider_id} 没有配置 API Key。"
            "请先到 ZCode 设置页给该供应商填入 Key，再回来拉取模型。"
            "（未带凭据的请求通常会被上游 WAF 拦成 403，看起来像端点不支持，其实是缺 Key。）"
        )

    candidates = [f"{base}/models"]
    if not base.endswith("/v1"):
        candidates.append(f"{base}/v1/models")

    last_err = None
    for url in candidates:
        try:
            data = _http_json(url, key)
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                pass
            if e.code in (403, 503) and CF_CHALLENGE_MARKER in body:
                raise RuntimeError(
                    f"{url} 被 Cloudflare 人机验证拦截（HTTP {e.code}）。"
                    "该站点要求浏览器环境，命令行客户端拿不到模型列表；"
                    "请改用该平台公布的支持模型列表，或在浏览器里复制模型 id 后手动添加。"
                )
            last_err = f"HTTP {e.code} at {url}"
            continue
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {e} at {url}"
            continue

        items = data.get("data") or data.get("models") or []
        ids = []
        for it in items:
            if isinstance(it, str):
                ids.append(it)
            elif isinstance(it, dict):
                mid = it.get("id") or it.get("name") or it.get("model")
                if mid:
                    ids.append(str(mid))
        if not ids:
            last_err = f"empty model list from {url}"
            continue

        return {
            "providerId": provider_id,
            "endpoint": url,
            "models": sorted(set(ids)),
            "total": len(set(ids)),
            "existing": models_of(rule),
        }

    raise RuntimeError(f"could not fetch models: {last_err}")


def tool_apply_models(args: dict) -> dict:
    provider_id = str(args.get("providerId") or "").strip()
    models = args.get("models") or []
    if not provider_id:
        raise RuntimeError("providerId is required")
    if not isinstance(models, list):
        raise RuntimeError("models must be a list of model ids")
    models = [str(m).strip() for m in models if str(m).strip()]
    if not models:
        raise RuntimeError("models is empty; nothing to apply")

    mode = str(args.get("mode") or "replace")
    p = config_path()
    cfg = load_config()
    rule = find_rule(cfg, provider_id)

    current = models_of(rule)
    if mode == "append":
        seen = set(current)
        merged = current + [m for m in models if m not in seen]
    else:
        merged = list(models)
    merged = sorted(set(merged))

    _sync_order(rule, merged)
    _atomic_write(p, cfg)

    return {
        "providerId": provider_id,
        "mode": mode,
        "count": len(merged),
        "added": len(set(merged) - set(current)),
        "removed": len(set(current) - set(merged)),
        "configPath": str(p),
        "backupPath": str(p.with_suffix(p.suffix + ".bak")),
    }


def tool_create_provider(args: dict) -> dict:
    provider_id = str(args.get("providerId") or "").strip()
    name = str(args.get("providerName") or "").strip()
    base_url = str(args.get("baseUrl") or "").strip()
    api_key = str(args.get("apiKey") or "").strip()
    api_type = str(args.get("apiType") or "openai-chat-completions").strip()
    group = str(args.get("group") or "standard-personal").strip()

    if not provider_id:
        raise RuntimeError("providerId is required")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", provider_id):
        raise RuntimeError("providerId 只能包含字母、数字、连字符和下划线，且以字母数字开头")
    if not name:
        raise RuntimeError("providerName is required")
    if not base_url:
        raise RuntimeError("baseUrl is required")
    if not re.match(r"^https?://", base_url):
        raise RuntimeError("baseUrl 必须以 http:// 或 https:// 开头")
    if api_type not in API_TYPES:
        raise RuntimeError(f"apiType 必须是 {API_TYPES} 之一")
    if group not in PROVIDER_GROUPS:
        raise RuntimeError(f"group 必须是 {PROVIDER_GROUPS} 之一")

    p = config_path()
    cfg = load_config()
    rules = provider_rules(cfg)
    if any(r.get("providerId") == provider_id for r in rules):
        raise RuntimeError(f"providerId 已存在: {provider_id}")

    conf = {
        "group": group,
        "api": {"type": api_type, "baseUrl": base_url.rstrip("/")},
        "personalModelIds": [],
        "modelOrder": [],
    }
    # The host schema requires a non-empty apiKey inside access, so omit the
    # block entirely when no key was supplied.
    if api_key:
        conf["access"] = {"type": "api-key", "apiKey": api_key}

    rule = {
        "providerId": provider_id,
        "providerName": name,
        "config": conf,
    }
    rules.append(rule)

    # providerOrder drives the sidebar order; append so the new provider shows up.
    order = cfg.get("config", {}).get("providerOrder")
    if isinstance(order, list):
        order.append(provider_id)

    _atomic_write(p, cfg)

    return {
        "providerId": provider_id,
        "providerName": name,
        "apiType": api_type,
        "baseUrl": base_url.rstrip("/"),
        "hasKey": bool(api_key),
        "configPath": str(p),
        "backupPath": str(p.with_suffix(p.suffix + ".bak")),
    }


def tool_set_provider_key(args: dict) -> dict:
    """Write or replace a provider's API key.

    Exists because a provider created without a key has no way to add one from
    the host's own settings page.
    """
    provider_id = str(args.get("providerId") or "").strip()
    api_key = str(args.get("apiKey") or "").strip()
    if not provider_id:
        raise RuntimeError("providerId is required")
    if not api_key:
        raise RuntimeError("apiKey is required")

    p = config_path()
    cfg = load_config()
    rule = find_rule(cfg, provider_id)
    c = rule.setdefault("config", {})
    access = c.get("access")
    if not isinstance(access, dict):
        access = {}
    access["type"] = access.get("type") or "api-key"
    access["apiKey"] = api_key
    c["access"] = access

    _atomic_write(p, cfg)
    return {
        "providerId": provider_id,
        "providerName": rule.get("providerName") or provider_id,
        "keyLength": len(api_key),
        "configPath": str(p),
        "backupPath": str(p.with_suffix(p.suffix + ".bak")),
    }


def tool_delete_provider(args: dict) -> dict:
    """Remove a provider and its entries in providerOrder.

    The host has no delete affordance for a provider that was created without a
    key, so this closes that gap. A .bak snapshot is written first.
    """
    provider_id = str(args.get("providerId") or "").strip()
    if not provider_id:
        raise RuntimeError("providerId is required")

    p = config_path()
    cfg = load_config()
    rules = provider_rules(cfg)
    idx = next((i for i, r in enumerate(rules) if r.get("providerId") == provider_id), -1)
    if idx < 0:
        raise RuntimeError(f"provider not found: {provider_id}")

    removed = rules.pop(idx)

    # providerOrder drives the sidebar; a stale id there would leave a ghost row.
    order = cfg.get("config", {}).get("providerOrder")
    if isinstance(order, list):
        cfg["config"]["providerOrder"] = [x for x in order if x != provider_id]

    # Per-model rules referencing the provider become dead weight.
    mcr = cfg.get("config", {}).get("modelConfigRules") or {}
    for key in ("providerModelRules", "manualProviderModelRules"):
        arr = mcr.get(key)
        if isinstance(arr, list):
            mcr[key] = [x for x in arr if x.get("providerId") != provider_id]

    _atomic_write(p, cfg)

    return {
        "deleted": provider_id,
        "providerName": removed.get("providerName") or provider_id,
        "remaining": len(rules),
        "configPath": str(p),
        "backupPath": str(p.with_suffix(p.suffix + ".bak")),
    }


TOOLS = [
    {
        "name": "list_providers",
        "description": "列出 provider_config.json 里的供应商及 baseUrl、是否有 Key、模型数。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "fetch_models",
        "description": "用该供应商已保存的 API Key 请求上游 /models，返回可用模型 id 和已配置的模型。",
        "inputSchema": {
            "type": "object",
            "properties": {"providerId": {"type": "string"}},
            "required": ["providerId"],
        },
    },
    {
        "name": "apply_models",
        "description": "把选中的模型 id 写入 personalModelIds 和 modelOrder。mode=replace 覆盖，append 追加。写前自动备份。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "providerId": {"type": "string"},
                "models": {"type": "array", "items": {"type": "string"}},
                "mode": {"type": "string", "enum": ["replace", "append"], "default": "replace"},
            },
            "required": ["providerId", "models"],
        },
    },
    {
        "name": "create_provider",
        "description": (
            "新建自定义供应商并写入 provider_config.json，同时追加到 providerOrder。"
            "apiType 必须是 ZCode 支持的格式。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "providerId": {"type": "string"},
                "providerName": {"type": "string"},
                "baseUrl": {"type": "string"},
                "apiKey": {"type": "string"},
                "apiType": {"type": "string", "enum": API_TYPES, "default": "openai-chat-completions"},
                "group": {"type": "string", "enum": PROVIDER_GROUPS, "default": "standard-personal"},
            },
            "required": ["providerId", "providerName", "baseUrl"],
        },
    },
    {
        "name": "set_provider_key",
        "description": "给已有供应商写入或替换 API Key。用于新建时留空、或 Key 失效需要更新的情况。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "providerId": {"type": "string"},
                "apiKey": {"type": "string"},
            },
            "required": ["providerId", "apiKey"],
        },
    },
    {
        "name": "delete_provider",
        "description": "删除供应商，同时清理 providerOrder 和该供应商的模型规则。写前自动备份。",
        "inputSchema": {
            "type": "object",
            "properties": {"providerId": {"type": "string"}},
            "required": ["providerId"],
        },
    },
]


def read_panel_html() -> str:
    return PANEL_FILE.read_text(encoding="utf-8")


RESOURCES = [
    {"uri": UI_URI, "name": "panel", "title": "模型选择器", "mimeType": "text/html"}
]


def send(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def reply(rid, result: dict) -> None:
    send({"jsonrpc": "2.0", "id": rid, "result": result})


def send_err(rid, code: int, message: str) -> None:
    send({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})


def handle(req: dict) -> None:
    rid = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}

    if method == "initialize":
        reply(
            rid,
            {
                "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                "capabilities": {"tools": {"listChanged": False}, "resources": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": "为供应商拉取上游模型列表并写入模型配置。",
            },
        )
        return

    if method and method.startswith("notifications/"):
        return

    if method == "ping":
        reply(rid, {})
        return

    if method == "tools/list":
        reply(rid, {"tools": TOOLS})
        return

    if method == "resources/list":
        reply(rid, {"resources": RESOURCES})
        return

    if method == "resources/read":
        uri = params.get("uri")
        if uri != UI_URI:
            send_err(rid, -32602, f"unknown resource: {uri}")
            return
        reply(
            rid,
            {"contents": [{"uri": UI_URI, "mimeType": "text/html", "text": read_panel_html()}]},
        )
        return

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        fn = {
            "list_providers": tool_list_providers,
            "fetch_models": tool_fetch_models,
            "apply_models": tool_apply_models,
            "create_provider": tool_create_provider,
            "set_provider_key": tool_set_provider_key,
            "delete_provider": tool_delete_provider,
        }.get(name)
        if fn is None:
            send_err(rid, -32602, f"unknown tool: {name}")
            return
        try:
            result = fn(args)
            reply(
                rid,
                {
                    "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    "structuredContent": result,
                    "isError": False,
                },
            )
        except Exception as e:  # noqa: BLE001
            log(f"{name} failed: {e}")
            reply(
                rid,
                {
                    "content": [{"type": "text", "text": f"{name} 失败: {e}"}],
                    "isError": True,
                },
            )
        return

    send_err(rid, -32601, f"method not found: {method}")


def main() -> None:
    log(f"ready (config={config_path()})")
    # The plugin store only paints icons whose URL starts with https:// (the
    # renderer checks `startsWith('https://')`), so serve the PNG over TLS on
    # loopback. The certificate is trusted in the CurrentUser Root store.
    try:
        import icon_server_tls

        icon_server_tls.start()
    except Exception as e:  # noqa: BLE001
        log(f"icon server not started: {e}")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        try:
            handle(req)
        except Exception as e:  # noqa: BLE001
            log(f"handler error: {e}")
            if req.get("id") is not None:
                send_err(req["id"], -32603, str(e))


if __name__ == "__main__":
    main()
