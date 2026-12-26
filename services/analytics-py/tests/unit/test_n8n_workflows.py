"""Structure and logic validation for the n8n workflows under ``workflows/n8n/`` (T031, T038).

``telegram-command-bot.json`` (research.md R-008) answers the owner's ``/price``, ``/preco`` and
``/watch`` Telegram commands behind a Header Auth webhook. ``deal-alert-dispatcher.json``
(research.md R-006) sends pending alerts to Discord and Telegram and acks each channel when Cloud
Scheduler calls its OIDC-verified webhook (003 contracts/n8n-webhooks.md). These tests check the
declarative JSON (no secrets, strict owner gate in front of every side effect, routing, HTTP
wiring, a webhook response on every path) and run the workflows' JavaScript (Code nodes and
expressions) under Node.js with stubbed n8n globals.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
from collections import deque
from pathlib import Path
from typing import Any, Final

import pytest

REPO_ROOT: Final = Path(__file__).resolve().parents[4]
BOT_PATH: Final = REPO_ROOT / "workflows" / "n8n" / "telegram-command-bot.json"
DISPATCHER_PATH: Final = REPO_ROOT / "workflows" / "n8n" / "deal-alert-dispatcher.json"

TRIGGER: Final = "Telegram webhook"
RESPOND: Final = "Respond 200 OK"
CONFIG: Final = "Workflow configuration"
GATE: Final = "Owner chat only"
PARSE: Final = "Parse command"
ROUTE: Final = "Route command"
COMPARE: Final = "Compare prices"
WATCH: Final = "Register watch"
FORMAT_PRICE: Final = "Format price reply"
FORMAT_WATCH: Final = "Format watch reply"
REPLY: Final = "Send reply"
CHECK: Final = "Check update_id"
VALID: Final = "Valid update_id?"
FIND: Final = "Find update_id"
IS_NEW: Final = "New update?"
SAVE: Final = "Save update_id"
PRUNE: Final = "Prune old update_ids"
DEDUP_TABLE: Final = "spawnops_telegram_dedup"
DATA_TABLE_NODES: Final = (FIND, SAVE, PRUNE)
# What "Prune old update_ids" (a Data Table delete) emits; "Parse command" must not read it as
# the update.
PRUNED_ROW: Final = {"id": 1, "updateId": 7, "createdAt": "2026-12-08T10:00:00.000Z"}

OWNER_CHAT_ID: Final = "123456789"
SIDE_EFFECT_TYPES: Final = frozenset(
    {
        "n8n-nodes-base.httpRequest",
        "n8n-nodes-base.telegram",
        "n8n-nodes-base.code",
        "n8n-nodes-base.dataTable",
    }
)

# Locally the JS logic tests skip without Node.js; in CI (GitHub sets CI=true) they must run.
requires_node = pytest.mark.skipif(
    shutil.which("node") is None and not os.environ.get("CI"), reason="Node.js is required"
)

# Runs one n8n Code-node body (or expression) with the n8n globals it uses stubbed.
NODE_HARNESS: Final = r"""
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const ref = (name) => {
  if (!(name in input.nodes)) throw new Error('unexpected node reference: ' + name);
  const item = { json: input.nodes[name] };
  return { first: () => item, item, all: () => [item] };
};
const items = Array.isArray(input.items)
  ? input.items.map((value) => ({ json: value }))
  : [{ json: input.json }];
const current = items[0] ?? { json: {} };
const $input = { first: () => current, item: current, all: () => items };
const fn = new AsyncFunction('$json', '$', '$input', input.code);
fn(current.json, ref, $input)
  .then((result) => process.stdout.write(JSON.stringify(result === undefined ? null : result)))
  .catch((error) => {
    process.stderr.write(String((error && error.stack) || error));
    process.exit(1);
  });
"""


@pytest.fixture(scope="module")
def bot() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(BOT_PATH.read_text("utf-8"))
    return document


def _node(workflow: dict[str, Any], name: str) -> dict[str, Any]:
    matches: list[dict[str, Any]] = [n for n in workflow["nodes"] if n["name"] == name]
    assert len(matches) == 1, f"expected exactly one node named {name!r}"
    return matches[0]


def _outputs(workflow: dict[str, Any], name: str) -> list[list[str]]:
    branches = workflow["connections"].get(name, {}).get("main", [])
    return [[edge["node"] for edge in branch] for branch in branches]


def _exec_js(
    code: str,
    *,
    json_input: Any = None,
    items: list[Any] | None = None,
    config: dict[str, Any] | None = None,
    nodes: dict[str, Any] | None = None,
) -> subprocess.CompletedProcess[str]:
    nodes = {
        CONFIG: config or {"owner_chat_id": OWNER_CHAT_ID, "api_base_url": "https://x"},
        **(nodes or {}),
    }
    body: dict[str, Any] = {"code": code, "json": json_input, "nodes": nodes}
    if items is not None:
        body["items"] = items
    payload = json.dumps(body)
    node_binary = shutil.which("node")
    assert node_binary is not None
    return subprocess.run(  # noqa: S603 - fixed local node binary and test-owned script
        [node_binary, "-e", NODE_HARNESS],
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def _run_js(
    code: str,
    *,
    json_input: Any = None,
    items: list[Any] | None = None,
    config: dict[str, Any] | None = None,
    nodes: dict[str, Any] | None = None,
) -> Any:
    completed = _exec_js(code, json_input=json_input, items=items, config=config, nodes=nodes)
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _run_js_error(
    code: str,
    *,
    json_input: Any = None,
    items: list[Any] | None = None,
    config: dict[str, Any] | None = None,
    nodes: dict[str, Any] | None = None,
) -> str:
    completed = _exec_js(code, json_input=json_input, items=items, config=config, nodes=nodes)
    assert completed.returncode != 0, f"expected JS error, got stdout: {completed.stdout!r}"
    return completed.stderr


def _code(workflow: dict[str, Any], name: str) -> str:
    node = _node(workflow, name)
    assert node["type"] == "n8n-nodes-base.code"
    assert node["parameters"].get("mode") == "runOnceForEachItem"
    code: str = node["parameters"]["jsCode"]
    return code


def _expression(value: str) -> str:
    match = re.fullmatch(r"=\{\{(.*)\}\}", value, flags=re.DOTALL)
    assert match is not None, value
    return match.group(1).strip()


def _update(message: dict[str, Any]) -> dict[str, Any]:
    """A Telegram update as the n8n Webhook node emits it: the JSON body sits under ``body``."""
    return {
        "headers": {"content-type": "application/json"},
        "params": {},
        "query": {},
        "body": {"update_id": 1, "message": message},
    }


def _respond_body(workflow: dict[str, Any], name: str) -> tuple[int, Any]:
    node = _node(workflow, name)
    assert node["type"] == "n8n-nodes-base.respondToWebhook"
    assert node["parameters"]["respondWith"] == "json"
    return node["parameters"]["options"]["responseCode"], json.loads(
        node["parameters"]["responseBody"]
    )


def _reachable(
    workflow: dict[str, Any], start: str, *, skip: tuple[str, int] | None = None
) -> set[str]:
    """Nodes reachable from ``start``, skipping output ``skip[1]`` of node ``skip[0]`` if given."""
    seen: set[str] = set()
    queue = deque([start])
    while queue:
        name = queue.popleft()
        if name in seen:
            continue
        seen.add(name)
        for index, branch in enumerate(_outputs(workflow, name)):
            if (name, index) == skip:
                continue
            queue.extend(branch)
    return seen


# --------------------------------------------------------------------------- structure & secrets


def test_bot_workflow_is_inactive_and_well_formed(bot: dict[str, Any]) -> None:
    assert bot["active"] is False
    names = [node["name"] for node in bot["nodes"]]
    assert len(names) == len(set(names))
    for source, outputs in bot["connections"].items():
        assert source in names
        for branch in outputs["main"]:
            for edge in branch:
                assert edge["node"] in names


def test_bot_workflow_has_no_hardcoded_secrets(bot: dict[str, Any]) -> None:
    raw = BOT_PATH.read_text("utf-8")
    assert not re.search(r"\d{6,12}:[A-Za-z0-9_-]{30,}", raw), "Telegram bot token literal"
    assert "api.telegram.org/bot" not in raw
    assert not re.search(r"Bearer\s+(?!<OPERATOR_API_TOKEN>)[A-Za-z0-9._~+/-]{8,}", raw)
    credentials = {
        (node["name"], kind, json.dumps(ref, sort_keys=True))
        for node in bot["nodes"]
        for kind, ref in node.get("credentials", {}).items()
    }
    assert credentials == {
        (TRIGGER, "httpHeaderAuth", '{"name": "SpawnOps Telegram webhook secret"}'),
        (REPLY, "telegramApi", '{"name": "SpawnOps Telegram bot"}'),
        (WATCH, "httpHeaderAuth", '{"name": "SpawnOps operator API token"}'),
    }
    config = {
        item["name"]: item["value"]
        for item in _node(bot, CONFIG)["parameters"]["assignments"]["assignments"]
    }
    assert set(config) == {"api_base_url", "owner_chat_id"}
    assert all("REPLACE" in value for value in config.values())


# 003 contracts/n8n-webhooks.md §2: Telegram POSTs updates to a Header Auth webhook; the workflow
# answers HTTP 200 on every path, holding the response until the reply is sent (cpu_idle = true).


def test_bot_is_triggered_by_a_header_auth_post_webhook(bot: dict[str, Any]) -> None:
    types = {node["type"] for node in bot["nodes"]}
    assert "n8n-nodes-base.telegramTrigger" not in types
    webhooks = [node for node in bot["nodes"] if node["type"] == "n8n-nodes-base.webhook"]
    assert [node["name"] for node in webhooks] == [TRIGGER]
    parameters = webhooks[0]["parameters"]
    assert parameters["httpMethod"] == "POST"
    assert parameters["path"] == "spawnops-telegram-bot"
    assert parameters["authentication"] == "headerAuth"
    assert parameters["responseMode"] == "responseNode"
    assert webhooks[0]["credentials"] == {
        "httpHeaderAuth": {"name": "SpawnOps Telegram webhook secret"}
    }
    assert webhooks[0]["webhookId"]
    # The wiring and parameter assertions below assume these node versions.
    versions = {node["name"]: node["typeVersion"] for node in bot["nodes"]}
    assert versions[TRIGGER] == 2
    assert versions[GATE] == 2.2
    assert versions[VALID] == 2.2
    assert versions[IS_NEW] == 2.2
    for name in DATA_TABLE_NODES:
        assert versions[name] == 1.1
    assert versions[RESPOND] == 1.1
    assert _outputs(bot, TRIGGER) == [[CONFIG]]
    assert _outputs(bot, CONFIG) == [[GATE]]


def test_owner_gate_guards_every_side_effect(bot: dict[str, Any]) -> None:
    assert _outputs(bot, GATE) == [[CHECK], [RESPOND]]

    # Everything reachable from the trigger without passing the gate's "true" output.
    seen = _reachable(bot, TRIGGER, skip=(GATE, 0))
    side_effects = {
        node["name"] for node in bot["nodes"] if node["type"] in SIDE_EFFECT_TYPES
    } & seen
    assert side_effects == set()
    assert RESPOND in seen, "non-owner updates must still get HTTP 200 (no Telegram retries)"


def test_every_bot_path_answers_200(bot: dict[str, Any]) -> None:
    status, body = _respond_body(bot, RESPOND)
    assert status == 200
    assert body == {"ok": True}
    respond_nodes = {
        node["name"] for node in bot["nodes"] if node["type"] == "n8n-nodes-base.respondToWebhook"
    }
    assert respond_nodes == {RESPOND}
    assert _outputs(bot, REPLY) == [[RESPOND]]
    # A failed Telegram send still continues to the response, so Telegram does not redeliver.
    assert _node(bot, REPLY)["onError"] == "continueRegularOutput"

    # No dead ends: every node reachable from the trigger wires every output, except the response.
    for name in _reachable(bot, TRIGGER):
        outputs = _outputs(bot, name)
        if name == RESPOND:
            assert all(branch == [] for branch in outputs)
        else:
            assert outputs, f"{name} has no outgoing connection"
            assert all(outputs), f"{name} has an unwired output"


def test_setup_notes_describe_the_webhook_setup(bot: dict[str, Any]) -> None:
    notes = _node(bot, "Setup notes")["parameters"]["content"]
    for fragment in (
        "SpawnOps Telegram webhook secret",
        "X-Telegram-Bot-Api-Secret-Token",
        "setWebhook",
        "secret_token",
        "/webhook/spawnops-telegram-bot",
        "getWebhookInfo",
        # The old telegramTrigger re-registers or deletes the webhook when (de)activated.
        "Deactivate any older copy",
        # Rotating the credential without setWebhook would 403 every update.
        "Rotate",
        # The update_id check needs this Data Table (002 research.md R-008).
        DEDUP_TABLE,
        "updateId",
        "N8N_CONCURRENCY_PRODUCTION_LIMIT",
    ):
        assert fragment in notes
    assert "Restrict to Chat IDs" not in notes
    assert "workflow ID" not in notes


@requires_node
@pytest.mark.parametrize(
    ("chat_id", "owner", "expected"),
    [
        (int(OWNER_CHAT_ID), OWNER_CHAT_ID, True),
        (OWNER_CHAT_ID, OWNER_CHAT_ID, True),
        (-1001234567890, "-1001234567890", True),
        (987654321, OWNER_CHAT_ID, False),
        (None, OWNER_CHAT_ID, False),
        (None, "", False),
        ("REPLACE_WITH_OWNER_CHAT_ID", "REPLACE_WITH_OWNER_CHAT_ID", False),
        (int(OWNER_CHAT_ID), f" {OWNER_CHAT_ID}", False),
    ],
)
@pytest.mark.parametrize("wrapped", [True, False], ids=["webhook-body", "top-level"])
def test_owner_gate_expression_is_strict(
    bot: dict[str, Any], chat_id: Any, owner: str, expected: bool, wrapped: bool
) -> None:
    message: dict[str, Any] = {"text": "/price hades"}
    if chat_id is not None:
        message["chat"] = {"id": chat_id}

    result = _run_js(
        f"return ({_gate_expression(bot)});",
        json_input=_update(message) if wrapped else {"message": message},
        config={"owner_chat_id": owner, "api_base_url": "https://x"},
    )

    assert result is expected


def _gate_expression(bot: dict[str, Any]) -> str:
    conditions = _node(bot, GATE)["parameters"]["conditions"]
    assert conditions["combinator"] == "and"
    (condition,) = conditions["conditions"]
    assert condition["operator"] == {"type": "boolean", "operation": "true", "singleValue": True}
    return _expression(condition["leftValue"])


@requires_node
@pytest.mark.parametrize("kind", ["edited_message", "channel_post", "callback_query"])
def test_owner_gate_rejects_updates_without_a_message(bot: dict[str, Any], kind: str) -> None:
    """Fail closed even if ``allowed_updates`` (set outside the repo) lets other updates through."""
    update = _update({})
    update["body"] = {
        "update_id": 1,
        kind: {"chat": {"id": int(OWNER_CHAT_ID)}, "text": "/price x"},
    }

    result = _run_js(f"return ({_gate_expression(bot)});", json_input=update)

    assert result is False


@requires_node
def test_owner_gate_prefers_the_webhook_body(bot: dict[str, Any]) -> None:
    """A top-level ``message`` never overrides the Telegram update in the request body."""
    update = _update({"chat": {"id": 987654321}, "text": "/price hades"})
    update["message"] = {"chat": {"id": int(OWNER_CHAT_ID)}, "text": "/price hades"}

    result = _run_js(f"return ({_gate_expression(bot)});", json_input=update)

    assert result is False


# --------------------------------------------------------------------------- update_id dedup
# Telegram re-delivers an update it has not seen answered within ~60 s, which every n8n cold start
# exceeds, and it does not promise in-order delivery (002 research.md R-008, 003 R-005,
# contracts/n8n-webhooks.md §2). Behind the owner gate, the bot keeps one Data Table row per
# update_id it has seen (pruned after 24 h) and answers an exact repeat with HTTP 200 only.


def test_dedup_runs_between_the_owner_gate_and_parse(bot: dict[str, Any]) -> None:
    assert _outputs(bot, GATE)[0] == [CHECK]
    assert _outputs(bot, CHECK) == [[VALID]]
    # An absent or invalid update_id answers 200 without touching the Data Table.
    assert _outputs(bot, VALID) == [[FIND], [RESPOND]]
    assert _outputs(bot, FIND) == [[IS_NEW]]
    # New update: record it before any API call or reply (at most once). Repeat: answer 200 only.
    assert _outputs(bot, IS_NEW) == [[SAVE], [RESPOND]]
    assert _outputs(bot, SAVE) == [[PRUNE]]
    assert _outputs(bot, PRUNE) == [[PARSE]]
    assert _reachable(bot, VALID, skip=(VALID, 0)) == {VALID, RESPOND}
    assert _reachable(bot, IS_NEW, skip=(IS_NEW, 0)) == {IS_NEW, RESPOND}


def test_dedup_nodes_use_the_data_table_by_name(bot: dict[str, Any]) -> None:
    for name in DATA_TABLE_NODES:
        node = _node(bot, name)
        assert node["type"] == "n8n-nodes-base.dataTable"
        parameters = node["parameters"]
        assert parameters["resource"] == "row"
        # By name, so no instance-specific table ID is committed or has to be mapped after import.
        assert parameters["dataTableId"] == {"__rl": True, "mode": "name", "value": DEDUP_TABLE}
    uuid = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    parameters = [_node(bot, name)["parameters"] for name in DATA_TABLE_NODES]
    assert not re.search(uuid, json.dumps(parameters))
    assert "cachedResult" not in BOT_PATH.read_text("utf-8")


def test_find_update_id_looks_up_the_exact_id(bot: dict[str, Any]) -> None:
    node = _node(bot, FIND)
    parameters = node["parameters"]
    assert parameters["operation"] == "get"
    assert parameters["matchType"] == "allConditions"
    assert parameters["filters"] == {
        "conditions": [
            {"keyName": "updateId", "condition": "eq", "keyValue": "={{ $json.update_id }}"}
        ]
    }
    assert parameters.get("returnAll", False) is False
    assert parameters["limit"] == 1
    # No match returns no rows; one empty item keeps the run going to "New update?".
    assert node["alwaysOutputData"] is True
    # A failed lookup stops the run without a 200, so Telegram re-delivers the update later.
    assert node.get("onError", "stopWorkflow") == "stopWorkflow"


def test_save_update_id_inserts_one_row_before_any_side_effect(bot: dict[str, Any]) -> None:
    node = _node(bot, SAVE)
    parameters = node["parameters"]
    assert parameters["operation"] == "insert"
    columns = parameters["columns"]
    assert columns["mappingMode"] == "defineBelow"
    assert columns["value"] == {"updateId": "={{ $('Check update_id').first().json.update_id }}"}
    assert [(column["id"], column["type"]) for column in columns["schema"]] == [
        ("updateId", "number")
    ]
    # A failed write stops the run before the API call or the reply.
    assert node.get("onError", "stopWorkflow") == "stopWorkflow"


def test_prune_is_best_effort_and_keeps_the_new_row(bot: dict[str, Any]) -> None:
    node = _node(bot, PRUNE)
    parameters = node["parameters"]
    assert parameters["operation"] == "deleteRows"
    assert parameters["matchType"] == "allConditions"
    # Only rows created more than 24 h ago: never the row "Save update_id" just wrote.
    assert parameters["filters"] == {
        "conditions": [
            {
                "keyName": "createdAt",
                "condition": "lt",
                "keyValue": "={{ $now.minus({ hours: 24 }).toISO() }}",
            }
        ]
    }
    assert parameters.get("options", {}).get("dryRun", False) is False
    # Deleting nothing, or failing, still lets the command run.
    assert node["alwaysOutputData"] is True
    assert node["onError"] == "continueRegularOutput"


def test_parse_command_runs_once_per_update(bot: dict[str, Any]) -> None:
    # The prune can emit several deleted rows: the command must still run (and reply) once.
    assert _node(bot, PARSE)["executeOnce"] is True


def _if_expression(bot: dict[str, Any], name: str) -> str:
    conditions = _node(bot, name)["parameters"]["conditions"]
    assert conditions["combinator"] == "and"
    assert conditions["options"]["typeValidation"] == "strict"
    (condition,) = conditions["conditions"]
    assert condition["operator"] == {"type": "boolean", "operation": "true", "singleValue": True}
    return _expression(condition["leftValue"])


@requires_node
@pytest.mark.parametrize(
    ("value", "expected"), [(True, True), (False, False), ("true", False), (None, False)]
)
def test_valid_update_id_gate_requires_a_strict_boolean(
    bot: dict[str, Any], value: Any, expected: bool
) -> None:
    result = _run_js(f"return ({_if_expression(bot, VALID)});", json_input={"valid": value})

    assert result is expected


@requires_node
@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ({}, True),  # no row: the Get node's alwaysOutputData item
        ({"id": 3, "updateId": 100, "createdAt": "2026-12-10T10:00:00.000Z"}, False),
    ],
)
def test_new_update_gate_is_true_only_without_a_stored_row(
    bot: dict[str, Any], found: dict[str, Any], expected: bool
) -> None:
    result = _run_js(f"return ({_if_expression(bot, IS_NEW)});", json_input=found)

    assert result is expected


def _with_id(update_id: Any) -> dict[str, Any]:
    update = _update({"chat": {"id": int(OWNER_CHAT_ID)}, "text": "/price hades"})
    update["body"]["update_id"] = update_id
    return update


@requires_node
@pytest.mark.parametrize("update_id", [1, 100, 2**53 - 1])
def test_check_update_id_accepts_positive_safe_integers(
    bot: dict[str, Any], update_id: int
) -> None:
    result = _run_js(_code(bot, CHECK), json_input=_with_id(update_id))

    assert result == {"json": {"update_id": update_id, "valid": True}}


@requires_node
@pytest.mark.parametrize("update_id", [None, 0, -5, "100", 1.5, 2**53, True, {"id": 1}], ids=repr)
def test_check_update_id_rejects_missing_or_invalid_ids(
    bot: dict[str, Any], update_id: Any
) -> None:
    update = _with_id(update_id)
    if update_id is None:
        del update["body"]["update_id"]

    result = _run_js(_code(bot, CHECK), json_input=update)

    # Not valid, so the run only answers 200: no lookup, no write, no reply.
    assert result == {"json": {"update_id": None, "valid": False}}


@requires_node
def test_check_update_id_prefers_the_webhook_body(bot: dict[str, Any]) -> None:
    update = _with_id(100)
    update["update_id"] = 5

    result = _run_js(_code(bot, CHECK), json_input=update)

    assert result == {"json": {"update_id": 100, "valid": True}}


@requires_node
def test_check_update_id_accepts_a_top_level_update_id(bot: dict[str, Any]) -> None:
    update = {"update_id": 100, "message": {"text": "/price hades"}}

    result = _run_js(_code(bot, CHECK), json_input=update)

    assert result == {"json": {"update_id": 100, "valid": True}}


# --------------------------------------------------------------------------- command parsing


def _parse(bot: dict[str, Any], update: dict[str, Any]) -> Any:
    """Runs "Parse command" after the dedup nodes: the update comes from the trigger node."""
    return _run_js(_code(bot, PARSE), json_input=PRUNED_ROW, nodes={TRIGGER: update})


@requires_node
@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("/price Hollow Knight", "Hollow Knight"),
        ("/preco   hollow   knight  ", "hollow knight"),
        ("/PRICE@SpawnOpsBot hades", "hades"),
        ("/preço hades", "hades"),
        ("/price " + "x" * 120, "x" * 120),
    ],
)
def test_parse_price_commands(bot: dict[str, Any], text: str, query: str) -> None:
    result = _parse(bot, _update({"text": text}))

    assert result == {"json": {"command": "price", "query": query}}


@requires_node
@pytest.mark.parametrize(
    ("text", "body"),
    [
        (
            "/watch epic cyberpunk-2077 BRL 7500",
            {
                "storefront": "epic",
                "external_id": "cyberpunk-2077",
                "currency": "BRL",
                "target_price_cents": 7500,
            },
        ),
        (
            "/watch Steam 1091500 usd 0",
            {
                "storefront": "steam",
                "external_id": "1091500",
                "currency": "USD",
                "target_price_cents": 0,
            },
        ),
        (
            "/watch@SpawnOpsBot epic hades BRL 2147483647",
            {
                "storefront": "epic",
                "external_id": "hades",
                "currency": "BRL",
                "target_price_cents": 2147483647,
            },
        ),
    ],
)
def test_parse_watch_commands(bot: dict[str, Any], text: str, body: dict[str, Any]) -> None:
    result = _parse(bot, _update({"text": text}))

    assert result == {"json": {"command": "watch", "body": body}}
    assert isinstance(result["json"]["body"]["target_price_cents"], int)


@requires_node
@pytest.mark.parametrize(
    "text",
    [
        "/price",
        "/preco    ",
        "/price " + "x" * 121,
        "/watch epic cyberpunk-2077 BRL",
        "/watch epic cyberpunk-2077 BRL 7500 extra",
        "/watch itch hades BRL 100",
        "/watch steam abc BRL 100",
        "/watch steam 0123 BRL 100",
        "/watch gog cyberpunk BRL 100",
        "/watch epic Hades BRL 100",
        "/watch steam 1091500 EUR 100",
        "/watch steam 1091500 BRL 12.50",
        "/watch steam 1091500 BRL -1",
        "/watch steam 1091500 BRL 1e3",
        "/watch steam 1091500 BRL 2147483648",
        "/watch nuuvem cyberpunk-2077 BRL 7500",  # removed from scope (research.md R-002)
        "/start",
        "hello",
        "",
    ],
)
def test_invalid_commands_reply_with_usage_hint(bot: dict[str, Any], text: str) -> None:
    result = _parse(bot, _update({"text": text}))

    assert result["json"]["command"] == "usage"
    hint = result["json"]["reply_text"]
    assert "/price" in hint
    assert "/watch" in hint
    assert "nuuvem" not in hint.lower()
    assert len(hint) <= 600


@requires_node
def test_non_text_messages_get_usage_hint(bot: dict[str, Any]) -> None:
    result = _parse(bot, _update({"sticker": {"file_id": "x"}}))

    assert result["json"]["command"] == "usage"


@requires_node
def test_parse_command_reads_the_webhook_body_first(bot: dict[str, Any]) -> None:
    update = _update({"text": "/price hades"})
    update["message"] = {"text": "/watch steam 1091500 BRL 100"}

    result = _parse(bot, update)

    assert result == {"json": {"command": "price", "query": "hades"}}


@requires_node
def test_parse_command_accepts_a_top_level_message(bot: dict[str, Any]) -> None:
    result = _parse(bot, {"message": {"text": "/preco hades"}})

    assert result == {"json": {"command": "price", "query": "hades"}}


def test_router_sends_each_command_to_its_handler(bot: dict[str, Any]) -> None:
    rules = _node(bot, ROUTE)["parameters"]["rules"]["values"]
    routes = {
        rule["outputKey"]: rule["conditions"]["conditions"][0]["rightValue"] for rule in rules
    }
    assert routes == {"price": "price", "watch": "watch", "usage": "usage"}
    for rule in rules:
        assert rule["conditions"]["conditions"][0]["leftValue"] == "={{ $json.command }}"
    assert _outputs(bot, ROUTE)[:3] == [[COMPARE], [WATCH], [REPLY]]
    assert _outputs(bot, COMPARE) == [[FORMAT_PRICE]]
    assert _outputs(bot, WATCH) == [[FORMAT_WATCH]]
    assert _outputs(bot, FORMAT_PRICE) == [[REPLY]]
    assert _outputs(bot, FORMAT_WATCH) == [[REPLY]]


def test_http_nodes_call_the_analytics_api(bot: dict[str, Any]) -> None:
    compare = _node(bot, COMPARE)
    assert compare["parameters"].get("method", "GET") == "GET"
    assert compare["parameters"]["url"].endswith("/api/v1/prices/compare")
    assert "credentials" not in compare
    query = {
        item["name"]: item["value"]
        for item in compare["parameters"]["queryParameters"]["parameters"]
    }
    assert query == {"q": "={{ $json.query }}"}

    watch = _node(bot, WATCH)
    assert watch["parameters"]["method"] == "POST"
    assert watch["parameters"]["url"].endswith("/api/v1/catalog/watch")
    assert watch["parameters"]["authentication"] == "genericCredentialType"
    assert watch["parameters"]["genericAuthType"] == "httpHeaderAuth"
    assert watch["parameters"]["jsonBody"] == "={{ JSON.stringify($json.body) }}"

    for node in (compare, watch):
        response = node["parameters"]["options"]["response"]["response"]
        assert response["fullResponse"] is True
        assert response["neverError"] is True
        assert node["parameters"]["options"]["timeout"] <= 15000


def test_reply_node_answers_the_owner_chat_as_html(bot: dict[str, Any]) -> None:
    reply = _node(bot, REPLY)
    assert reply["type"] == "n8n-nodes-base.telegram"
    assert (
        reply["parameters"]["chatId"]
        == "={{ $('Workflow configuration').first().json.owner_chat_id }}"
    )
    # Without a parse mode, the n8n 3.4.4 Telegram node sends legacy Markdown, not plain text.
    assert reply["parameters"]["additionalFields"]["parse_mode"] == "HTML"
    assert reply["parameters"]["additionalFields"]["appendAttribution"] is False


def _sent_text(bot: dict[str, Any], reply_text: str) -> str:
    """The text "Send reply" passes to Telegram for ``reply_text``."""
    expression = _expression(_node(bot, REPLY)["parameters"]["text"])
    sent = _run_js(f"return {expression}", json_input={"reply_text": reply_text})
    assert isinstance(sent, str)
    return sent


def _assert_shown_literally(sent: str, reply_text: str) -> None:
    """Telegram parses ``sent`` as HTML: no tags, only known entities, and the original text."""
    assert "<" not in sent
    assert ">" not in sent
    assert re.sub(r"&(?:amp|lt|gt);", "", sent).count("&") == 0
    assert html.unescape(sent) == reply_text


@requires_node
@pytest.mark.parametrize(
    "reply_text",
    [
        "https://www.gog.com/en/game/cyberpunk_2077",
        "Tom & Jerry <b>_*[`",
        "already escaped: &lt;b&gt; &amp;",
        "\u2b50 tracked\nR$ 59,95",
    ],
)
def test_reply_text_is_shown_literally(bot: dict[str, Any], reply_text: str) -> None:
    _assert_shown_literally(_sent_text(bot, reply_text), reply_text)


@requires_node
def test_usage_hints_are_shown_literally(bot: dict[str, Any]) -> None:
    usage = _parse(bot, _update({"text": "/start"}))["json"]["reply_text"]
    invalid_watch = _run_js(_code(bot, FORMAT_WATCH), json_input=_http(422, {}))["json"]

    for reply_text in (usage, invalid_watch["reply_text"]):
        assert "<external_id>" in reply_text
        _assert_shown_literally(_sent_text(bot, reply_text), reply_text)


@pytest.mark.parametrize("name", [PARSE, CHECK, FORMAT_PRICE, FORMAT_WATCH])
def test_code_nodes_use_integer_arithmetic_only(bot: dict[str, Any], name: str) -> None:
    code = _code(bot, name)
    for forbidden in ("parseFloat", "toFixed", "/ 100", "/100", "Math.round", "toLocaleString"):
        assert forbidden not in code


# --------------------------------------------------------------------------- reply formatting


def _offer(storefront: str, external_id: str, final: int, **overrides: Any) -> dict[str, Any]:
    return {
        "storefront": storefront,
        "external_id": external_id,
        "title": f"Game {external_id}",
        "currency": overrides.pop("currency", "BRL"),
        "base_price_cents": overrides.pop("base", final),
        "final_price_cents": final,
        "discount_percent": overrides.pop("discount", 0),
        "store_url": f"https://store.example/{storefront}/{external_id}",
        "is_tracked": overrides.pop("is_tracked", False),
        "beats_historical_low": overrides.pop("beats", False),
    }


def _comparison(**overrides: Any) -> dict[str, Any]:
    return {
        "query": "hades",
        "normalized_query": "hades",
        "currency_filter": None,
        "cache_hit": False,
        "partial_failure": False,
        "offers_by_currency": {},
        "storefront_statuses": [],
        "fetched_at": "2026-11-30T12:00:00Z",
        **overrides,
    }


def _http(status: int, body: Any, headers: dict[str, str] | None = None) -> dict[str, Any]:
    return {"statusCode": status, "headers": headers or {}, "body": body}


@requires_node
def test_price_reply_lists_top_five_per_currency_with_exact_cents(bot: dict[str, Any]) -> None:
    brl = [_offer("steam", str(i), 1000 + i) for i in range(1, 7)]
    brl[0] = _offer(
        "gog", "hades", 123456789, base=246913578, discount=50, is_tracked=True, beats=True
    )
    usd = [_offer("gog", "1", 1999, currency="USD"), _offer("epic", "hades", 5, currency="USD")]
    body = _comparison(
        offers_by_currency={"BRL": brl, "USD": usd},
        partial_failure=True,
        storefront_statuses=[
            {
                "storefront": "epic",
                "currency": "BRL",
                "status": "timeout",
                "offer_count": 0,
                "latency_ms": 4000,
                "error": "timed out",
            },
            {
                "storefront": "gog",
                "currency": "USD",
                "status": "skipped",
                "offer_count": 0,
                "latency_ms": 0,
                "error": None,
            },
        ],
    )

    reply = _run_js(_code(bot, FORMAT_PRICE), json_input=_http(200, body))["json"]["reply_text"]

    assert "R$ 1.234.567,89" in reply
    assert "R$ 2.469.135,78" in reply
    assert "-50%" in reply
    assert "R$ 10,02" in reply
    assert "R$ 10,05" in reply
    assert "R$ 10,06" not in reply, "only the top 5 BRL offers are listed"
    assert "US$ 19.99" in reply
    assert "US$ 0.05" in reply
    assert reply.index("BRL") < reply.index("USD")
    assert "https://store.example/gog/hades" in reply
    assert "tracked" in reply.lower()
    assert "historical low" in reply.lower()
    assert "Epic Games Store" in reply
    assert "timeout" in reply
    assert "skipped" not in reply
    assert len(reply) <= 4096


@requires_node
def test_price_reply_without_offers(bot: dict[str, Any]) -> None:
    body = _comparison(offers_by_currency={"BRL": [], "USD": []})

    reply = _run_js(_code(bot, FORMAT_PRICE), json_input=_http(200, body))["json"]["reply_text"]

    assert "No offers found" in reply
    assert "hades" in reply


@requires_node
def test_price_reply_on_rate_limit_shows_retry_after(bot: dict[str, Any]) -> None:
    response = _http(
        429, {"detail": "rate limited", "retry_after_seconds": 42}, {"retry-after": "42"}
    )

    reply = _run_js(_code(bot, FORMAT_PRICE), json_input=response)["json"]["reply_text"]

    assert "42" in reply


@requires_node
@pytest.mark.parametrize("status", [500, 502, 503, 422])
def test_price_reply_on_errors_is_sanitized(bot: dict[str, Any], status: int) -> None:
    response = _http(status, {"detail": "Traceback secret internal detail"})

    reply = _run_js(_code(bot, FORMAT_PRICE), json_input=response)["json"]["reply_text"]

    assert str(status) in reply
    assert "Traceback" not in reply


@requires_node
@pytest.mark.parametrize(("status", "word"), [(201, "Registered"), (200, "Updated")])
def test_watch_reply_confirms_registration(bot: dict[str, Any], status: int, word: str) -> None:
    body = {
        "action": "created" if status == 201 else "updated",
        "game_id": "1b4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b",
        "game_title": "Cyberpunk 2077",
        "listing": {
            "id": "2c4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b",
            "storefront": "epic",
            "external_id": "cyberpunk-2077",
            "currency": "BRL",
            "target_price_cents": 7500,
            "status": "active",
            "store_url": "https://store.epicgames.com/p/cyberpunk-2077",
        },
    }

    reply = _run_js(_code(bot, FORMAT_WATCH), json_input=_http(status, body))["json"]["reply_text"]

    assert word in reply
    assert "Cyberpunk 2077" in reply
    assert "Epic Games Store" in reply
    assert "R$ 75,00" in reply
    assert "https://store.epicgames.com/p/cyberpunk-2077" in reply


@requires_node
@pytest.mark.parametrize(
    ("status", "fragment"),
    [(401, "token"), (422, "/watch"), (500, "HTTP 500"), (503, "HTTP 503")],
)
def test_watch_reply_on_errors(bot: dict[str, Any], status: int, fragment: str) -> None:
    response = _http(status, {"detail": "Traceback secret internal detail"})

    reply = _run_js(_code(bot, FORMAT_WATCH), json_input=response)["json"]["reply_text"]

    assert fragment in reply
    assert "Traceback" not in reply


# =========================================================================== deal-alert-dispatcher

D_CONFIG: Final = "Workflow configuration"
D_EXPAND: Final = "Expand deliveries"
D_SEND_DISCORD: Final = "Send Discord embed"
D_SEND_TELEGRAM: Final = "Send Telegram message"
D_VERIFY_TELEGRAM: Final = "Verify Telegram response"
D_TELEGRAM_FAILED: Final = "Telegram failed"
D_DISCORD_DELIVERED: Final = "Discord delivered"
D_DISCORD_FAILED: Final = "Discord failed"
D_REPORT: Final = "Report delivery status"
D_ACK_CHECK: Final = "Ack check"
D_WEBHOOK: Final = "Dispatcher webhook"
D_EXTRACT_TOKEN: Final = "Extract bearer token"
D_VERIFY_OIDC: Final = "Verify Google OIDC token"
D_VALIDATE_CLAIMS: Final = "Validate OIDC claims"
D_AUTHORIZED: Final = "Authorized scheduler?"
D_RESPOND_401: Final = "Respond 401 Unauthorized"
D_RESPOND_200: Final = "Respond 200 OK"
D_FETCH: Final = "Fetch pending alerts"
D_ANY_DELIVERIES: Final = "Any deliveries?"
D_LOOP: Final = "Loop over deliveries"
D_ROUTE: Final = "Route by channel"
OIDC_AUDIENCE: Final = "https://n8n-123456789012.us-central1.run.app"
SCHEDULER_SA_EMAIL: Final = "sa-scheduler@spawnops-prod.iam.gserviceaccount.com"
# Shape-only stand-in for a Google ID token (three base64url segments); never a real token.
FAKE_JWT: Final = "header-segment.payload_segment.signature-segment"
ALERT_ID: Final = "1b4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b"
BOT_TOKEN: Final = "123456789:AAH-abcdefghijklmnopqrstuvwxyz_0123456"


@pytest.fixture(scope="module")
def dispatcher() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(DISPATCHER_PATH.read_text("utf-8"))
    return document


def _dispatcher_code(workflow: dict[str, Any], name: str) -> str:
    node = _node(workflow, name)
    assert node["type"] == "n8n-nodes-base.code"
    code: str = node["parameters"]["jsCode"]
    return code


def _source_delivery(channel: str = "telegram") -> dict[str, Any]:
    return {D_EXPAND: {"alert_id": ALERT_ID, "channel": channel, "attempt_count": 0}}


def _alert(**overrides: Any) -> dict[str, Any]:
    return {
        "id": ALERT_ID,
        "snapshot_id": "2c4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b",
        "listing_id": "3d4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b",
        "game_title": "Cyberpunk 2077",
        "storefront": "steam",
        "currency": "BRL",
        "base_price_cents": 19990,
        "final_price_cents": 7996,
        "discount_percent": 60,
        "is_historical_low": True,
        "triggered_rules": ["all_time_low"],
        "store_url": "https://store.steampowered.com/app/1091500/",
        "cross_store_context": None,
        "deliveries": [
            {"channel": "discord", "status": "pending", "attempt_count": 0},
            {"channel": "telegram", "status": "failed", "attempt_count": 1},
        ],
        "created_at": "2026-11-30T12:00:00Z",
        **overrides,
    }


def _context(**overrides: Any) -> dict[str, Any]:
    return {
        "is_best_tracked_price": False,
        "cheapest_competing_storefront": "gog",
        "cheapest_competing_price_cents": 6990,
        "cheapest_competing_store_url": "https://www.gog.com/en/game/1207658691",
        "cheapest_competing_collected_at": "2026-11-30T11:00:00Z",
        **overrides,
    }


def _expand(workflow: dict[str, Any], alert: dict[str, Any]) -> dict[str, dict[str, Any]]:
    items = _run_js(
        _dispatcher_code(workflow, D_EXPAND),
        json_input=alert,
        nodes={D_CONFIG: {"api_base_url": "https://x", "telegram_chat_id": "42"}},
    )
    return {item["json"]["channel"]: item["json"] for item in items}


def _discord_text(item: dict[str, Any]) -> str:
    embed = item["discord_embed"]
    parts = [embed["description"], *(field["value"] for field in embed.get("fields", []))]
    return "\n".join(parts)


# --------------------------------------------------------------------------- structure & secrets


def test_dispatcher_workflow_is_inactive_and_well_formed(dispatcher: dict[str, Any]) -> None:
    assert dispatcher["active"] is False
    names = [node["name"] for node in dispatcher["nodes"]]
    assert len(names) == len(set(names))
    for source, outputs in dispatcher["connections"].items():
        assert source in names
        for branch in outputs["main"]:
            for edge in branch:
                assert edge["node"] in names


def test_dispatcher_workflow_has_no_hardcoded_secrets(dispatcher: dict[str, Any]) -> None:
    raw = DISPATCHER_PATH.read_text("utf-8")
    assert not re.search(r"\d{6,12}:[A-Za-z0-9_-]{30,}", raw), "Telegram bot token literal"
    assert "api.telegram.org/bot" not in raw
    assert not re.search(r"discord(?:app)?\.com/api/webhooks/\d", raw), "Discord webhook literal"
    assert not re.search(r"Bearer\s+(?!<OPERATOR_API_TOKEN>)[A-Za-z0-9._~+/-]{8,}", raw)
    credentials = {
        (node["name"], kind, json.dumps(ref, sort_keys=True))
        for node in dispatcher["nodes"]
        for kind, ref in node.get("credentials", {}).items()
    }
    assert credentials == {
        (D_SEND_DISCORD, "discordWebhookApi", '{"name": "SpawnOps Discord webhook"}'),
        (D_SEND_TELEGRAM, "telegramApi", '{"name": "SpawnOps Telegram bot"}'),
        (D_REPORT, "httpHeaderAuth", '{"name": "SpawnOps operator API token"}'),
    }
    config = {
        item["name"]: item["value"]
        for item in _node(dispatcher, D_CONFIG)["parameters"]["assignments"]["assignments"]
    }
    assert set(config) == {
        "api_base_url",
        "telegram_chat_id",
        "expected_oidc_audience",
        "expected_scheduler_sa_email",
    }
    assert all("REPLACE" in value for value in config.values())


def test_telegram_success_is_verified_before_any_delivered_ack(dispatcher: dict[str, Any]) -> None:
    """FR-018: the Telegram node's success output never acks ``delivered`` unverified."""
    send = _node(dispatcher, D_SEND_TELEGRAM)
    assert send["onError"] == "continueErrorOutput"
    assert _outputs(dispatcher, D_SEND_TELEGRAM) == [[D_VERIFY_TELEGRAM], [D_TELEGRAM_FAILED]]
    assert _outputs(dispatcher, D_VERIFY_TELEGRAM) == [[D_REPORT]]
    assert _outputs(dispatcher, D_TELEGRAM_FAILED) == [[D_REPORT]]
    for name in (D_VERIFY_TELEGRAM, D_TELEGRAM_FAILED):
        assert _node(dispatcher, name)["parameters"]["mode"] == "runOnceForEachItem"
    assert "Telegram delivered" not in {node["name"] for node in dispatcher["nodes"]}


def test_dispatcher_polls_bounded_pending_alerts(dispatcher: dict[str, Any]) -> None:
    fetch = _node(dispatcher, "Fetch pending alerts")
    assert fetch["parameters"]["url"].endswith("/api/v1/alerts/pending")
    query = {
        item["name"]: item["value"] for item in fetch["parameters"]["queryParameters"]["parameters"]
    }
    assert query == {"limit": "20", "max_attempts": "5"}


@pytest.mark.parametrize(
    "name",
    [
        D_EXPAND,
        D_VERIFY_TELEGRAM,
        D_TELEGRAM_FAILED,
        D_DISCORD_DELIVERED,
        D_DISCORD_FAILED,
        D_ACK_CHECK,
    ],
)
def test_dispatcher_code_nodes_use_integer_arithmetic_only(
    dispatcher: dict[str, Any], name: str
) -> None:
    code = _dispatcher_code(dispatcher, name)
    for forbidden in ("parseFloat", "toFixed", "/ 100", "/100", "Math.round", "toLocaleString"):
        assert forbidden not in code


# --------------------------------------------------------------------------- webhook trigger & OIDC
# 003 contracts/n8n-webhooks.md §1: Cloud Scheduler POSTs with a Google OIDC ID token; the
# workflow verifies it before any analytics-py, Discord or Telegram call and answers on every path.


def _dispatcher_config(**overrides: str) -> dict[str, str]:
    return {
        "api_base_url": "https://x",
        "telegram_chat_id": "42",
        "expected_oidc_audience": OIDC_AUDIENCE,
        "expected_scheduler_sa_email": SCHEDULER_SA_EMAIL,
        **overrides,
    }


def test_dispatcher_is_triggered_by_a_post_webhook(dispatcher: dict[str, Any]) -> None:
    types = {node["type"] for node in dispatcher["nodes"]}
    assert "n8n-nodes-base.scheduleTrigger" not in types
    webhooks = [node for node in dispatcher["nodes"] if node["type"] == "n8n-nodes-base.webhook"]
    assert [node["name"] for node in webhooks] == [D_WEBHOOK]
    parameters = webhooks[0]["parameters"]
    assert parameters["httpMethod"] == "POST"
    assert parameters["path"] == "spawnops-dispatch-alerts"
    assert parameters["responseMode"] == "responseNode"
    assert parameters.get("authentication", "none") == "none", "OIDC is verified in-workflow"
    assert webhooks[0]["webhookId"]
    # The wiring and parameter assertions below assume these node versions.
    versions = {node["name"]: node["typeVersion"] for node in dispatcher["nodes"]}
    assert versions[D_WEBHOOK] == 2
    assert versions[D_AUTHORIZED] == versions[D_ANY_DELIVERIES] == 2.2
    assert versions[D_RESPOND_401] == versions[D_RESPOND_200] == 1.1
    assert versions[D_VERIFY_OIDC] == versions[D_FETCH] == 4.2
    assert versions[D_LOOP] == 3
    # Cloud Scheduler's attempt_deadline is n8n_dispatch_timeout_seconds (300) + 30s (R-002).
    assert dispatcher["settings"]["executionTimeout"] == 300


def test_oidc_verification_runs_before_the_alert_fetch(dispatcher: dict[str, Any]) -> None:
    assert _outputs(dispatcher, D_WEBHOOK) == [[D_CONFIG]]
    assert _outputs(dispatcher, D_CONFIG) == [[D_EXTRACT_TOKEN]]
    assert _outputs(dispatcher, D_EXTRACT_TOKEN) == [[D_VERIFY_OIDC]]
    assert _outputs(dispatcher, D_VERIFY_OIDC) == [[D_VALIDATE_CLAIMS]]
    assert _outputs(dispatcher, D_VALIDATE_CLAIMS) == [[D_AUTHORIZED]]
    assert _outputs(dispatcher, D_AUTHORIZED) == [[D_FETCH], [D_RESPOND_401]]


def test_unauthorized_requests_get_401_and_reach_no_side_effect(
    dispatcher: dict[str, Any],
) -> None:
    status, body = _respond_body(dispatcher, D_RESPOND_401)
    assert status == 401
    assert body == {"error": "unauthorized"}
    assert all(branch == [] for branch in _outputs(dispatcher, D_RESPOND_401))

    reachable = _reachable(dispatcher, D_WEBHOOK, skip=(D_AUTHORIZED, 0))
    assert D_RESPOND_401 in reachable
    assert (
        reachable & {D_FETCH, D_EXPAND, D_SEND_DISCORD, D_SEND_TELEGRAM, D_REPORT, D_ACK_CHECK}
        == set()
    )
    assert D_RESPOND_200 not in reachable


def test_tokeninfo_request_is_bounded_and_never_throws(dispatcher: dict[str, Any]) -> None:
    verify = _node(dispatcher, D_VERIFY_OIDC)
    assert verify["type"] == "n8n-nodes-base.httpRequest"
    assert verify["parameters"].get("method", "GET") == "GET"
    assert verify["parameters"]["url"] == "https://oauth2.googleapis.com/tokeninfo"
    assert "credentials" not in verify
    # A tokeninfo timeout or network error must become a 401, not a workflow error (HTTP 500).
    assert verify["onError"] == "continueRegularOutput"
    query = {
        item["name"]: item["value"]
        for item in verify["parameters"]["queryParameters"]["parameters"]
    }
    assert set(query) == {"id_token"}
    options = verify["parameters"]["options"]
    assert options["timeout"] == 5000
    response = options["response"]["response"]
    assert response["fullResponse"] is True
    assert response["neverError"] is True
    assert response["responseFormat"] == "json"


@requires_node
def test_tokeninfo_request_sends_the_extracted_token(dispatcher: dict[str, Any]) -> None:
    query = _node(dispatcher, D_VERIFY_OIDC)["parameters"]["queryParameters"]["parameters"]
    (id_token,) = [item["value"] for item in query if item["name"] == "id_token"]

    result = _run_js(f"return ({_expression(id_token)});", json_input={"bearer_token": FAKE_JWT})

    assert result == FAKE_JWT


@requires_node
@pytest.mark.parametrize(
    ("headers", "token"),
    [
        pytest.param({"authorization": f"Bearer {FAKE_JWT}"}, FAKE_JWT, id="bearer"),
        pytest.param({"Authorization": f"Bearer {FAKE_JWT}"}, FAKE_JWT, id="header-key-case"),
        pytest.param({"authorization": f"bearer {FAKE_JWT}"}, FAKE_JWT, id="scheme-case"),
        pytest.param({"authorization": f"  Bearer   {FAKE_JWT}  "}, FAKE_JWT, id="whitespace"),
        pytest.param({}, "", id="missing"),
        pytest.param({"authorization": ""}, "", id="empty"),
        pytest.param({"authorization": "Bearer"}, "", id="scheme-only"),
        pytest.param({"authorization": "Basic dXNlcjpwYXNz"}, "", id="basic"),
        pytest.param({"authorization": FAKE_JWT}, "", id="no-scheme"),
        pytest.param({"authorization": "Bearer not-a-jwt"}, "", id="one-segment"),
        pytest.param({"authorization": "Bearer a.b.c.d"}, "", id="four-segments"),
        pytest.param({"authorization": "Bearer a..c"}, "", id="empty-segment"),
        pytest.param({"authorization": f"Bearer {FAKE_JWT} extra"}, "", id="trailing-junk"),
        pytest.param({"authorization": "Bearer a.b+c/d=.e"}, "", id="non-base64url"),
        pytest.param({"authorization": "Bearer " + "a" * 4096 + ".b.c"}, "", id="oversized"),
    ],
)
def test_extract_bearer_token(
    dispatcher: dict[str, Any], headers: dict[str, str], token: str
) -> None:
    result = _run_js(
        _code(dispatcher, D_EXTRACT_TOKEN),
        json_input=_dispatcher_config(),
        config=_dispatcher_config(),
        nodes={D_WEBHOOK: {"headers": headers, "params": {}, "query": {}, "body": {}}},
    )

    assert result == {"json": {"bearer_token": token}}


def _tokeninfo(status: int = 200, **claims: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "iss": "https://accounts.google.com",
        "aud": OIDC_AUDIENCE,
        "azp": "112233445566778899000",
        "sub": "112233445566778899000",
        "email": SCHEDULER_SA_EMAIL,
        "email_verified": "true",
        "exp": "4102444800",
        "iat": "4102441200",
        "alg": "RS256",
        "typ": "JWT",
    }
    for key, value in claims.items():
        if value is None:
            body.pop(key, None)
        else:
            body[key] = value
    return {"statusCode": status, "headers": {}, "body": body}


@requires_node
@pytest.mark.parametrize(
    ("response", "config", "authorized"),
    [
        pytest.param(_tokeninfo(), {}, True, id="valid"),
        pytest.param(_tokeninfo(iss="accounts.google.com"), {}, True, id="bare-issuer"),
        pytest.param(_tokeninfo(email_verified=True), {}, True, id="verified-boolean"),
        pytest.param(
            _tokeninfo(),
            {"expected_oidc_audience": OIDC_AUDIENCE + "/"},
            True,
            id="configured-audience-trailing-slash",
        ),
        pytest.param(_tokeninfo(400), {}, False, id="tokeninfo-400"),
        pytest.param(_tokeninfo(500), {}, False, id="tokeninfo-500"),
        pytest.param(_tokeninfo(iss="https://evil.example"), {}, False, id="wrong-issuer"),
        pytest.param(_tokeninfo(iss=None), {}, False, id="no-issuer"),
        pytest.param(
            _tokeninfo(aud="https://analytics-py-123456789012.us-central1.run.app"),
            {},
            False,
            id="wrong-audience",
        ),
        pytest.param(_tokeninfo(aud=None), {}, False, id="no-audience"),
        pytest.param(
            _tokeninfo(email="attacker@evil-project.iam.gserviceaccount.com"),
            {},
            False,
            id="wrong-email",
        ),
        pytest.param(
            _tokeninfo(email=SCHEDULER_SA_EMAIL.upper()), {}, False, id="email-case-differs"
        ),
        pytest.param(_tokeninfo(email=None), {}, False, id="no-email"),
        pytest.param(_tokeninfo(email_verified="false"), {}, False, id="unverified-email"),
        pytest.param(_tokeninfo(email_verified=None), {}, False, id="no-email-verified"),
        pytest.param(
            {"statusCode": 200, "headers": {}, "body": "<html>error</html>"},
            {},
            False,
            id="non-json-body",
        ),
        pytest.param({"statusCode": 200, "headers": {}}, {}, False, id="no-body"),
        pytest.param({"error": "ECONNRESET"}, {}, False, id="request-error-item"),
        pytest.param(
            _tokeninfo(aud="https://REPLACE-WITH-N8N-CLOUD-RUN-URL.run.app"),
            {"expected_oidc_audience": "https://REPLACE-WITH-N8N-CLOUD-RUN-URL.run.app"},
            False,
            id="placeholder-audience",
        ),
        pytest.param(
            _tokeninfo(email="REPLACE_WITH_SCHEDULER_SA_EMAIL"),
            {"expected_scheduler_sa_email": "REPLACE_WITH_SCHEDULER_SA_EMAIL"},
            False,
            id="placeholder-email",
        ),
        pytest.param(
            _tokeninfo(aud=""), {"expected_oidc_audience": ""}, False, id="empty-audience"
        ),
        pytest.param(
            _tokeninfo(email=""), {"expected_scheduler_sa_email": ""}, False, id="empty-email"
        ),
    ],
)
def test_validate_oidc_claims_fails_closed(
    dispatcher: dict[str, Any],
    response: dict[str, Any],
    config: dict[str, str],
    authorized: bool,
) -> None:
    result = _run_js(
        _code(dispatcher, D_VALIDATE_CLAIMS),
        json_input=response,
        config=_dispatcher_config(**config),
    )

    assert result == {"json": {"authorized": authorized}}


@requires_node
@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ({"authorized": True}, True),
        ({"authorized": "true"}, False),
        ({"authorized": 1}, False),
        ({"authorized": False}, False),
        ({}, False),
    ],
)
def test_authorized_gate_requires_a_strict_boolean(
    dispatcher: dict[str, Any], item: dict[str, Any], expected: bool
) -> None:
    conditions = _node(dispatcher, D_AUTHORIZED)["parameters"]["conditions"]
    assert conditions["combinator"] == "and"
    (condition,) = conditions["conditions"]
    assert condition["operator"] == {"type": "boolean", "operation": "true", "singleValue": True}

    result = _run_js(f"return ({_expression(condition['leftValue'])});", json_input=item)

    assert result is expected


# --------------------------------------------------------------------------- 200 response paths


def test_fetch_reads_the_api_base_url_from_the_configuration(dispatcher: dict[str, Any]) -> None:
    """After the OIDC gate ``$json`` holds the claims verdict, not the configuration."""
    fetch = _node(dispatcher, D_FETCH)
    assert fetch["parameters"]["url"] == (
        "={{ $('Workflow configuration').first().json.api_base_url }}/api/v1/alerts/pending"
    )
    assert fetch["alwaysOutputData"] is True, "an empty [] batch must still reach Respond 200 OK"


def test_every_authorized_path_answers_200(dispatcher: dict[str, Any]) -> None:
    status, body = _respond_body(dispatcher, D_RESPOND_200)
    assert status == 200
    assert body == {"status": "ok"}
    assert all(branch == [] for branch in _outputs(dispatcher, D_RESPOND_200))
    respond_nodes = {
        node["name"]
        for node in dispatcher["nodes"]
        if node["type"] == "n8n-nodes-base.respondToWebhook"
    }
    assert respond_nodes == {D_RESPOND_200, D_RESPOND_401}

    assert _outputs(dispatcher, D_FETCH) == [[D_EXPAND]]
    assert _outputs(dispatcher, D_EXPAND) == [[D_ANY_DELIVERIES]]
    assert _outputs(dispatcher, D_ANY_DELIVERIES) == [[D_LOOP], [D_RESPOND_200]]
    # splitInBatches v3: output 0 is "done", output 1 is "loop".
    assert _outputs(dispatcher, D_LOOP) == [[D_ACK_CHECK], [D_ROUTE]]
    assert _outputs(dispatcher, D_ACK_CHECK) == [[D_RESPOND_200]]
    assert _node(dispatcher, D_REPORT)["onError"] == "continueRegularOutput"
    assert (
        _node(dispatcher, D_ACK_CHECK)["parameters"].get("mode", "runOnceForAllItems")
        == "runOnceForAllItems"
    )


@requires_node
def test_ack_check_passes_when_all_acks_succeed(dispatcher: dict[str, Any]) -> None:
    """Healthy acks — including a channel failure successfully acked as ``failed`` — pass."""
    items = [
        {"alert_id": ALERT_ID, "channel": "discord", "status": "delivered"},
        {
            "alert_id": ALERT_ID,
            "channel": "telegram",
            "status": "failed",
            "last_error": "Telegram Bot API HTTP 403 (error_code=403)",
        },
    ]

    result = _run_js(_dispatcher_code(dispatcher, D_ACK_CHECK), items=items)

    assert isinstance(result, list)
    assert len(result) >= 1


@requires_node
def test_ack_check_passes_on_empty_batch(dispatcher: dict[str, Any]) -> None:
    result = _run_js(_dispatcher_code(dispatcher, D_ACK_CHECK), items=[])

    assert isinstance(result, list)
    assert len(result) >= 1


@requires_node
@pytest.mark.parametrize(
    ("items", "expected_message"),
    [
        pytest.param(
            [
                {"alert_id": ALERT_ID, "channel": "discord", "status": "delivered"},
                {
                    "error": {
                        "message": "Authorization failed - please check your credentials",
                        "httpCode": "401",
                        "description": "Bearer super-secret-operator-token https://analytics.example/api/v1/alerts",
                    }
                },
            ],
            "Delivery ack failed for 1 of 2 deliveries",
            id="one-of-two-failed",
        ),
        pytest.param(
            [
                {"error": '403 - {"detail":"invalid operator token"}'},
                {"error": {"message": "ECONNREFUSED https://analytics.example/internal"}},
            ],
            "Delivery ack failed for 2 of 2 deliveries",
            id="all-failed",
        ),
    ],
)
def test_ack_check_throws_sanitized_error_when_any_ack_fails(
    dispatcher: dict[str, Any], items: list[dict[str, Any]], expected_message: str
) -> None:
    stderr = _run_js_error(_dispatcher_code(dispatcher, D_ACK_CHECK), items=items)

    assert expected_message in stderr
    for forbidden in (
        "super-secret-operator-token",
        "https://analytics.example",
        "invalid operator token",
        "Authorization failed",
        "ECONNREFUSED",
    ):
        assert forbidden not in stderr


@requires_node
@pytest.mark.parametrize(
    "fetched",
    [
        pytest.param({}, id="empty-batch-placeholder-item"),
        pytest.param({"id": "not-a-uuid"}, id="only-invalid-alerts"),
        pytest.param(_alert(deliveries=[]), id="no-dispatchable-deliveries"),
    ],
)
def test_batches_without_deliveries_yield_one_sentinel(
    dispatcher: dict[str, Any], fetched: dict[str, Any]
) -> None:
    items = _run_js(
        _dispatcher_code(dispatcher, D_EXPAND),
        json_input=fetched,
        nodes={D_CONFIG: _dispatcher_config()},
    )

    assert items == [{"json": {"no_deliveries": True}}]


@requires_node
@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ({"no_deliveries": True}, False),
        ({"alert_id": ALERT_ID, "channel": "discord", "attempt_count": 0}, True),
        ({"alert_id": ALERT_ID, "channel": "telegram", "attempt_count": 2}, True),
    ],
)
def test_any_deliveries_gate_routes_the_sentinel_to_respond(
    dispatcher: dict[str, Any], item: dict[str, Any], expected: bool
) -> None:
    conditions = _node(dispatcher, D_ANY_DELIVERIES)["parameters"]["conditions"]
    assert conditions["combinator"] == "and"
    (condition,) = conditions["conditions"]
    assert condition["operator"] == {"type": "boolean", "operation": "true", "singleValue": True}

    result = _run_js(f"return ({_expression(condition['leftValue'])});", json_input=item)

    assert result is expected


# --------------------------------------------------------------------------- Telegram verification


@requires_node
@pytest.mark.parametrize(
    "response",
    [
        pytest.param({"ok": True, "result": {"message_id": 42, "chat": {"id": 1}}}, id="body"),
        pytest.param(
            {"statusCode": 200, "body": {"ok": True, "result": {"message_id": 42}}},
            id="full-response",
        ),
    ],
)
def test_telegram_ok_true_with_2xx_is_acked_delivered(
    dispatcher: dict[str, Any], response: dict[str, Any]
) -> None:
    result = _run_js(
        _dispatcher_code(dispatcher, D_VERIFY_TELEGRAM),
        json_input=response,
        nodes=_source_delivery(),
    )

    assert result == {
        "json": {"alert_id": ALERT_ID, "channel": "telegram", "ack": {"status": "delivered"}}
    }


@requires_node
@pytest.mark.parametrize(
    ("response", "summary"),
    [
        pytest.param(
            {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"},
            "Telegram Bot API ok=false (error_code=400)",
            id="ok-false",
        ),
        pytest.param(
            {"ok": "true", "result": {"message_id": 42}},
            "Telegram Bot API response not ok",
            id="ok-string",
        ),
        pytest.param({}, "Telegram Bot API response not ok", id="empty"),
        pytest.param(
            {"ok": True, "result": {}}, "Telegram Bot API response not ok", id="no-message-id"
        ),
        pytest.param(
            {"statusCode": 500, "body": {"ok": True, "result": {"message_id": 42}}},
            "Telegram Bot API HTTP 500",
            id="non-2xx-with-ok-true",
        ),
        pytest.param(
            {"statusCode": 403, "body": {"ok": False, "error_code": 403, "description": "x"}},
            "Telegram Bot API HTTP 403 (error_code=403)",
            id="non-2xx-ok-false",
        ),
        pytest.param(
            {"statusCode": 200, "body": {"ok": False, "error_code": 429}},
            "Telegram Bot API HTTP 200 (error_code=429)",
            id="2xx-ok-false",
        ),
        pytest.param(
            {"error": "Bad Request: chat not found"},
            "Telegram Bot API HTTP 400 (error_code=400)",
            id="error-item-on-success-output",
        ),
    ],
)
def test_telegram_responses_without_ok_true_are_acked_failed(
    dispatcher: dict[str, Any], response: dict[str, Any], summary: str
) -> None:
    result = _run_js(
        _dispatcher_code(dispatcher, D_VERIFY_TELEGRAM),
        json_input=response,
        nodes=_source_delivery(),
    )

    assert result == {
        "json": {
            "alert_id": ALERT_ID,
            "channel": "telegram",
            "ack": {"status": "failed", "error_message": summary},
        }
    }


@requires_node
@pytest.mark.parametrize(
    ("error", "summary"),
    [
        pytest.param(
            "Bad Request: chat not found", "Telegram Bot API HTTP 400 (error_code=400)", id="400"
        ),
        pytest.param("Unauthorized", "Telegram Bot API HTTP 401 (error_code=401)", id="401-bare"),
        pytest.param(
            "Forbidden: bot was blocked by the user",
            "Telegram Bot API HTTP 403 (error_code=403)",
            id="403",
        ),
        pytest.param(
            "Too Many Requests: retry after 5",
            "Telegram Bot API HTTP 429 (error_code=429)",
            id="429",
        ),
        pytest.param(
            {"httpCode": "502", "message": "Bad gateway - the service failed"},
            "Telegram Bot API HTTP 502",
            id="http-code-field",
        ),
        pytest.param(
            {"httpCode": "400", "description": "Bad Request: message is too long"},
            "Telegram Bot API HTTP 400 (error_code=400)",
            id="http-code-and-description",
        ),
        pytest.param(
            f"request to https://api.telegram.org/bot{BOT_TOKEN}/sendMessage failed, ETIMEDOUT",
            "Telegram Bot API timeout",
            id="timeout-with-token",
        ),
        pytest.param(
            f"getaddrinfo ENOTFOUND bot{BOT_TOKEN}",
            "Telegram Bot API delivery failed",
            id="unknown-with-token",
        ),
        # Numbers inside the description are not HTTP statuses.
        pytest.param(
            "Bad Request: can't parse entities: Can't find end of the entity starting at byte "
            "offset 412",
            "Telegram Bot API HTTP 400 (error_code=400)",
            id="markdown-offset-is-not-a-status",
        ),
        pytest.param(
            "Too Many Requests: retry after 500",
            "Telegram Bot API HTTP 429 (error_code=429)",
            id="retry-after-is-not-a-status",
        ),
        pytest.param(
            '403 - {"ok":false,"error_code":403,"description":"Forbidden: bot was blocked"}',
            "Telegram Bot API HTTP 403 (error_code=403)",
            id="request-status-code-error-prefix",
        ),
    ],
)
def test_telegram_failures_keep_only_sanitized_http_and_error_codes(
    dispatcher: dict[str, Any], error: Any, summary: str
) -> None:
    result = _run_js(
        _dispatcher_code(dispatcher, D_TELEGRAM_FAILED),
        json_input={"error": error},
        nodes=_source_delivery(),
    )

    ack = result["json"]["ack"]
    assert ack == {"status": "failed", "error_message": summary}
    assert BOT_TOKEN not in json.dumps(result)
    assert "chat not found" not in ack["error_message"]


# --------------------------------------------------------------------------- cross_store_context


@requires_node
def test_alert_messages_without_cross_store_context_have_no_comparison_line(
    dispatcher: dict[str, Any],
) -> None:
    items = _expand(dispatcher, _alert())

    assert set(items) == {"discord", "telegram"}
    assert "R$ 79,96" in items["telegram"]["telegram_text"]
    assert "R$ 199,90" in _discord_text(items["discord"])
    for text in (items["telegram"]["telegram_text"], _discord_text(items["discord"])):
        assert "Cheaper" not in text
        assert "Best tracked price" not in text


@requires_node
def test_alert_messages_show_cheaper_competing_store(dispatcher: dict[str, Any]) -> None:
    items = _expand(dispatcher, _alert(cross_store_context=_context()))

    discord = _discord_text(items["discord"])
    telegram = items["telegram"]["telegram_text"]
    for text in (discord, telegram):
        assert "Cheaper at GOG: R$ 69,90" in text
        assert "https://www.gog.com/en/game/1207658691" in text


@requires_node
def test_alert_messages_flag_the_best_tracked_price(dispatcher: dict[str, Any]) -> None:
    context = _context(
        is_best_tracked_price=True,
        cheapest_competing_storefront="epic",
        cheapest_competing_price_cents=123456789,
        cheapest_competing_store_url="https://store.epicgames.com/p/cyberpunk-2077",
    )

    items = _expand(dispatcher, _alert(cross_store_context=context))

    for text in (_discord_text(items["discord"]), items["telegram"]["telegram_text"]):
        assert "Best tracked price in BRL" in text
        assert "Epic Games Store R$ 1.234.567,89" in text


@requires_node
def test_usd_cross_store_context_uses_usd_formatting(dispatcher: dict[str, Any]) -> None:
    alert = _alert(
        currency="USD",
        base_price_cents=5999,
        final_price_cents=2999,
        discount_percent=50,
        cross_store_context=_context(
            cheapest_competing_storefront="gog",
            cheapest_competing_price_cents=2499,
            cheapest_competing_store_url="https://www.gog.com/en/game/cyberpunk_2077",
        ),
    )

    items = _expand(dispatcher, alert)

    assert "Cheaper at GOG: US$ 24.99" in items["telegram"]["telegram_text"]
    # Telegram legacy Markdown: the underscore in the URL is escaped.
    assert "cyberpunk\\_2077" in items["telegram"]["telegram_text"]
    assert "https://www.gog.com/en/game/cyberpunk_2077" in _discord_text(items["discord"])


@requires_node
@pytest.mark.parametrize(
    "context",
    [
        pytest.param(_context(cheapest_competing_price_cents=69.9), id="float-price"),
        pytest.param(_context(cheapest_competing_price_cents=-1), id="negative-price"),
        pytest.param(_context(cheapest_competing_storefront="itch"), id="unknown-storefront"),
        pytest.param(_context(cheapest_competing_storefront="nuuvem"), id="removed-nuuvem"),
        pytest.param(_context(cheapest_competing_store_url="http://www.gog.com/x"), id="http-url"),
        pytest.param(_context(cheapest_competing_store_url="javascript:alert(1)"), id="script-url"),
        pytest.param(_context(is_best_tracked_price="no"), id="non-boolean-flag"),
        pytest.param("cheaper elsewhere", id="not-an-object"),
    ],
)
def test_malformed_cross_store_context_is_omitted_but_alert_is_sent(
    dispatcher: dict[str, Any], context: Any
) -> None:
    items = _expand(dispatcher, _alert(cross_store_context=context))

    assert set(items) == {"discord", "telegram"}
    for text in (_discord_text(items["discord"]), items["telegram"]["telegram_text"]):
        assert "Cheaper" not in text
        assert "Best tracked price" not in text
        assert "javascript" not in text
