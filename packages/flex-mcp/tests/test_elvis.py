"""ELVIS: the persona, multiple-choice questions, and FLEX's docs, through an MCP client."""

import asyncio
import json

from mcp import Client
from mcp_types import ElicitResult

from flex.config import FlexConfig
from flex_mcp.bench import Bench
from flex_mcp.server import INSTRUCTIONS, NAME, OWN_ANSWER, build


def server():
    return build(Bench(FlexConfig()))


def data(result):
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


def call(tool, args, elicitation_callback=None):
    async def go():
        async with Client(server(), elicitation_callback=elicitation_callback) as client:
            return await client.call_tool(tool, args)

    return asyncio.run(go())


QUESTION = {"question": "Which lock-in value should I record?",
            "options": ["X on channel 1 (recommended)", "DC mean on channel 1"]}


def test_elvis_is_who_the_ai_talks_as():
    assert NAME == "ELVIS"
    assert "You are ELVIS, the Experimental Lab Virtual Intelligence System" in INSTRUCTIONS
    assert "ask_user" in INSTRUCTIONS and "Never claim to be a model of your own" in INSTRUCTIONS

    async def go():
        async with Client(server()) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            prompts = {p.name for p in (await client.list_prompts()).prompts}
            opening = await client.get_prompt("elvis", {})
            return tools, prompts, opening

    tools, prompts, opening = asyncio.run(go())
    assert {"ask_user", "docs", "station", "submit_run"} <= tools
    assert "elvis" in prompts
    assert "Introduce yourself as ELVIS" in opening.messages[0].content.text


def test_a_question_is_a_multiple_choice_where_the_app_can_show_one():
    seen = {}

    async def person(context, params):
        seen["message"] = params.message
        seen["choices"] = params.requested_schema["properties"]["choice"]["enum"]
        return ElicitResult(action="accept", content={"choice": "DC mean on channel 1", "details": ""})

    answer = data(call("ask_user", QUESTION, person))
    assert answer == {"shown": True, "answered": True, "choice": "DC mean on channel 1", "details": ""}
    assert seen["message"] == QUESTION["question"]
    assert seen["choices"] == [*QUESTION["options"], OWN_ANSWER]


def test_the_person_can_answer_in_their_own_words():
    async def person(context, params):
        return ElicitResult(action="accept", content={"choice": OWN_ANSWER, "details": "Y on channel 2"})

    assert data(call("ask_user", QUESTION, person))["choice"] == "Y on channel 2"


def test_a_dismissed_question_is_not_taken_as_an_answer():
    async def person(context, params):
        return ElicitResult(action="decline")

    answer = data(call("ask_user", QUESTION, person))
    assert answer["answered"] is False and "Do not guess" in answer["note"]


def test_without_choices_in_the_app_it_asks_in_chat_with_letters():
    answer = data(call("ask_user", QUESTION))
    assert answer["shown"] is False
    assert "A) X on channel 1 (recommended)" in answer["do_this"]
    assert "B) DC mean on channel 1" in answer["do_this"] and "C) Something else" in answer["do_this"]


def test_docs_cover_flex_and_each_installed_app():
    pages = {p["id"] for p in data(call("docs", {}))["pages"]}
    assert {"quickstart", "concepts/configuration", "concepts/agents"} <= pages
    assert {"apps/dscan/guide", "apps/dscan/readme", "apps/pulse-shaper/guide"} <= pages

    page = data(call("docs", {"topic": "configuration"}))
    assert page["id"] == "concepts/configuration" and "[instruments." in page["text"]
    found = data(call("docs", {"query": "beam block shutter"}))["pages"]
    assert "apps/dscan/readme" in {p["id"] for p in found}


def test_an_unknown_page_says_how_to_find_one():
    result = call("docs", {"topic": "no such page"})
    assert result.is_error and "call docs() for the list" in result.content[0].text
