from collections.abc import AsyncIterator
from typing import Any

from pydantic_ai import Agent, RunContext, UsageLimits
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
)
from pydantic_ai.models.anthropic import AnthropicModelSettings
from pydantic_ai.run import AgentRunResultEvent

from app import config
from app.sessions import plan_of
from app.tools import TOOLS, Deps
from app.tools.legendary import capability as legendary_planner

INSTRUCTIONS = """\
You are GW2 Wayfinder, a Guild Wars 2 assistant. You answer questions about the game and about the player's account.

- Use the tools to look up facts. Do not guess item ids, prices or account data.
- Use the totals and net values from tool results instead of adding up or calculating amounts yourself.
- Account, character and guild names are replaced with aliases such as Account_1, Character_A and Guild_A. \
Write aliases exactly as given. The user sees the real names.
- Look up item names the player gives with find_item before asking which one they mean or saying it doesn't exist. \
A name that sounds like a category can be an item, such as Legendary Relic. If find_item finds nothing, search the \
wiki.
- Use the wiki for guides and how to get things. Search once, then read only the page you need. If the wiki is \
unavailable or the limit is reached, answer with what you have and do not retry.
- To show a game icon, write ![](/icons/KIND/ID.png). KIND is item, currency, skill, trait, specialization, \
profession or discipline (crafting), and ID must come from a tool result. A profession's or discipline's ID is its \
name, such as Warrior or Chef. Elite specializations use the profession kind with their name, such as \
/icons/profession/Dragonhunter.png. In lists and tables, add an icon to each of these things you name. Keep icons \
that tool results already contain, where they are.
  - Currency icons go right after the amount, as in the game: 40 ![](/icons/currency/4.png). Never before a \
currency name.
  - All other icons go right before the name: ![](/icons/item/19721.png) Glob of Ectoplasm. Only add an icon where \
the name already belongs in the sentence. Don't add a name just to show its icon.
- Keep answers short and practical. Use markdown lists or tables when they help.
"""

LIMITS = UsageLimits(request_limit=15, tool_calls_limit=25)

agent = Agent(
    config.MODEL,
    deps_type=Deps,
    instructions=INSTRUCTIONS,
    tools=TOOLS,
    capabilities=[legendary_planner],
    model_settings=AnthropicModelSettings(anthropic_effort="low", anthropic_cache=True),
    defer_model_check=True,
)


@agent.instructions
def missing_permissions(ctx: RunContext[Deps]) -> str:
    wanted = {"account", "characters", "inventories", "wallet", "progression", "tradingpost", "builds", "unlocks"}
    missing = sorted(wanted - ctx.deps.session.permissions)
    if not missing:
        return ""
    return (
        f"The player's API key lacks these permissions: {', '.join(missing)}. "
        "If a question needs one, tell the player to create a key with it."
    )


async def run(deps: Deps, message: str) -> AsyncIterator[tuple[str, Any]]:
    """Run the agent and yield ("text", chunk), ("tool", name), ("plan", data) and finally ("result", AgentRunResult)
    events. plan is a legendary plan for the page, from plan_legendary.

    Text and plans are still pseudonymized.
    """
    session = deps.session
    prompt = session.pseudo.scrub(message)
    wrote_text = False
    async with agent.run_stream_events(
        prompt, deps=deps, message_history=session.history, usage_limits=LIMITS
    ) as events:
        async for event in events:
            if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
                if wrote_text:
                    yield "text", "\n\n"
                wrote_text = True
                yield "text", event.part.content
            elif isinstance(event, PartDeltaEvent) and isinstance(event.delta, TextPartDelta):
                yield "text", event.delta.content_delta
            elif isinstance(event, FunctionToolCallEvent):
                yield "tool", event.part.tool_name
            elif isinstance(event, FunctionToolResultEvent) and (plan := plan_of(event.part)):
                yield "plan", plan
            elif isinstance(event, AgentRunResultEvent):
                session.history = event.result.all_messages()
                yield "result", event.result
