"""The bot on a Replicate model: chat format, tool calls as JSON, the reserve."""

import json
from decimal import Decimal
from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from assistant.models import AssistantSettings, Conversation
from assistant.replicate_client import (
    ReplicateClient,
    ReplicateError,
    drop_echo,
    parse_reply,
    to_chat_messages,
)
from assistant.service import run_turn
from assistant.tools import TOOLS

from .test_assistant import CatalogMixin, FakeClient, _response, _text

LUNA = AssistantSettings.MODEL_LUNA
HAIKU = AssistantSettings.MODEL_HAIKU
REQUEST = "assistant.replicate_client.requests.request"


def _http(status_code=201, **data):
    response = mock.Mock(status_code=status_code, text=json.dumps(data))
    response.json.return_value = data
    return response


def _done(*parts, tokens_in=1000, tokens_out=100):
    return _http(
        status="succeeded",
        output=list(parts),
        metrics={"token_input_count": tokens_in, "token_output_count": tokens_out},
    )


def _call(name, **args):
    return json.dumps({"tools": [{"name": name, "input": args}]}, ensure_ascii=False)


class ParseReplyTests(SimpleTestCase):
    def test_plain_text_with_buttons(self):
        text = "Яка кімната?\n[[Вітальня|Спальня]]"
        self.assertEqual(parse_reply(text), [{"type": "text", "text": text}])

    def test_calls_even_in_a_fence_or_after_chatter(self):
        for text in (
            _call("search_products", query="сірий"),
            "```json\n" + _call("search_products", query="сірий") + "\n```",
            "Зараз гляну. " + _call("search_products", query="сірий"),
            '{"name": "search_products", "input": {"query": "сірий"}}',
        ):
            block = parse_reply(text)[0]
            self.assertEqual((block["type"], block["name"]), ("tool_use", "search_products"))
            self.assertEqual(block["input"], {"query": "сірий"})
            # Claude rejects ids with other characters if it takes over the chat.
            self.assertRegex(block["id"], r"^[a-zA-Z0-9_-]+$")

    def test_draft_repeated_as_the_answer_is_shown_once(self):
        answer = "Для кімнати 4 на 4.5 м підійде 3.0х4.0."
        self.assertEqual(drop_echo(f"{answer}{answer}\n[[Сірі|Бежеві]]"), f"{answer}\n[[Сірі|Бежеві]]")
        self.assertEqual(drop_echo(f"{answer}\n\n{answer}"), answer)
        for text in (answer, "Так. Так.", f"{answer}\n[[Сірі]]"):
            self.assertEqual(drop_echo(text), text)

    def test_empty_or_broken(self):
        for text in ("", "  ", '{"tools": [{"name": "search', '{"tools": []}', '{"tools": [{"input": {}}]}'):
            self.assertIsNone(parse_reply(text), text)


class ChatFormatTests(SimpleTestCase):
    def test_history_from_claude_becomes_plain_chat(self):
        chat = to_chat_messages("Ти консультант.", TOOLS, [
            {"role": "user", "content": "хочу сірий"},
            {"role": "system", "content": "[Контекст: телефон]"},
            {"role": "assistant", "content": [
                {"type": "text", "text": "Шукаю"},
                {"type": "tool_use", "id": "t1", "name": "search_products", "input": {"query": "сірий"}},
            ]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": '{"found":1}'}]},
            {"role": "assistant", "content": [{"type": "text", "text": "Є Mira."}]},
        ])
        self.assertEqual([m["role"] for m in chat], ["system", "user", "system", "assistant", "system", "assistant"])
        for tool in TOOLS:
            self.assertIn(f'"name":"{tool["name"]}"', chat[0]["content"])
        self.assertEqual(json.loads(chat[3]["content"])["tools"][0]["input"], {"query": "сірий"})
        self.assertIn('search_products: {"found":1}', chat[4]["content"])
        self.assertTrue(all(isinstance(m["content"], str) for m in chat))


class ClientTests(SimpleTestCase):
    def ask(self, *responses, timeout=20, messages=None):
        with mock.patch(REQUEST, side_effect=list(responses)) as self.http:
            return ReplicateClient("r8-test", timeout=timeout).create(
                model=LUNA, system="s", tools=TOOLS, max_tokens=500,
                messages=messages or [{"role": "user", "content": "привіт"}], output_config={"effort": "low"},
            )

    def test_reply_and_usage(self):
        reply = self.ask(_done("Віта", "ю!", tokens_in=900, tokens_out=7))
        self.assertEqual(reply.content, [{"type": "text", "text": "Вітаю!"}])
        self.assertEqual((reply.stop_reason, reply.usage.input_tokens, reply.usage.output_tokens), ("end_turn", 900, 7))
        method, url = self.http.call_args.args
        self.assertEqual((method, url), ("post", f"https://api.replicate.com/v1/models/{LUNA}/predictions"))
        self.assertEqual(self.http.call_args.kwargs["json"]["input"]["reasoning_effort"], "low")

    def test_slow_prediction_is_polled(self):
        with mock.patch("assistant.replicate_client.time.sleep"):
            reply = self.ask(_http(status="processing", urls={"get": "https://api/p1"}), _done("Ок"))
        self.assertEqual(reply.content[0]["text"], "Ок")
        self.assertEqual(self.http.call_args.args, ("get", "https://api/p1"))

    def test_broken_call_is_asked_again_and_both_are_counted(self):
        reply = self.ask(_done('{"tools": [{"name": "sea'), _done(_call("view_cart")))
        self.assertEqual(reply.content[0]["name"], "view_cart")
        self.assertEqual(reply.usage.input_tokens, 2000)
        with self.assertRaises(ReplicateError) as err:
            self.ask(_done(""), _done('{"tools": ['))
        self.assertEqual(err.exception.kind, "bad_output")

    def test_promise_without_a_search_is_asked_again(self):
        reply = self.ask(_done("Підберу сірі килими."), _done(_call("search_products", query="сірий")))
        self.assertEqual(reply.content[0]["name"], "search_products")
        # Still only words the second time: the buyer gets them, not an error.
        self.assertEqual(self.ask(_done("Підберу."), _done("Яка кімната?")).content[0]["text"], "Яка кімната?")
        self.assertEqual(self.ask(_done("Підберу."), _done("")).content[0]["text"], "Підберу.")

    def test_offer_after_a_search_is_not_a_promise(self):
        found = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "{}"}]}]
        self.ask(_done("Є Mira. Якщо хочете, підберу ще."), messages=found)
        self.assertEqual(self.http.call_count, 1)
        self.ask(_done("Є Mira. Зараз перевірю ворс."), _done(_call("get_product", product_id=1)), messages=found)
        self.assertEqual(self.http.call_count, 2)

    def test_failures_have_a_reason(self):
        for response, kind in (
            (_http(402, detail="Insufficient credit"), "billing"),
            (_http(401), "auth"),
            (_http(429), "rate_limit"),
            (_http(500), "api_500"),
            (_http(status="failed", error="boom"), "prediction_failed"),
            (requests.Timeout(), "timeout"),
            (requests.ConnectionError(), "connection"),
        ):
            with self.assertRaises(ReplicateError) as err:
                self.ask(response)
            self.assertEqual(err.exception.kind, kind)
        with self.assertRaises(ReplicateError) as err:
            self.ask(_http(status="starting", urls={"get": "https://api/p1"}), timeout=0)
        self.assertEqual(err.exception.kind, "timeout")


@override_settings(REPLICATE_API_TOKEN="r8-test", ANTHROPIC_API_KEY="")
class TurnTests(CatalogMixin, TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.settings_obj = AssistantSettings.load()
        self.settings_obj.enabled, self.settings_obj.model = True, LUNA
        self.settings_obj.save()
        self.conv = Conversation.objects.create()

    def turn(self, text="хочу сірий"):
        return run_turn(self.make_request(), self.conv, text, settings=self.settings_obj)

    def add_claude(self, *replies):
        self.settings_obj.api_key = "sk-ant-test"
        self.settings_obj.save()
        return mock.patch("anthropic.Anthropic", return_value=FakeClient([_response([_text(r)]) for r in replies]))

    def test_tool_round_gives_a_product_card_and_the_right_cost(self):
        answer = "Ось сірий [килим Mira](/catalog/product/mira-grey/), 3200 грн.\n[[Показати ще]]"
        with mock.patch(REQUEST, side_effect=[_done(_call("search_products", query="сірий")), _done(answer)]) as http:
            reply = self.turn()
        self.assertEqual(reply["products"][0]["id"], self.product.pk)
        self.assertEqual(reply["quick_replies"], ["Показати ще"])
        self.assertNotIn("tools", reply["content"])
        # The second request carries the price from the database, not from the model.
        self.assertIn('"price": 3200', http.call_args.kwargs["json"]["input"]["messages"][-1]["content"])
        self.conv.refresh_from_db()
        self.assertEqual(self.conv.cost_usd, Decimal("0.00064"))  # 2 x (1000 in, 100 out)

    def test_claude_takes_over_mid_turn_and_the_failed_model_rests(self):
        responses = [_done(_call("add_to_cart", size_id=self.attr.pk)), _http(402, detail="Insufficient credit")]
        with self.add_claude("Додала.", "Так, є.") as claude, mock.patch(REQUEST, side_effect=responses) as http:
            reply = self.turn("додай сірий")
            self.assertEqual(reply["content"], "Додала.")
            self.assertTrue(reply["cart_changed"])  # the first round is not repeated
            self.assertEqual(self.turn("а є ще?")["content"], "Так, є.")
        self.assertEqual(http.call_count, 2)
        self.assertEqual([c["model"] for c in claude.return_value.calls], [HAIKU, HAIKU])

    def test_replicate_is_the_reserve_for_claude(self):
        self.settings_obj.model = HAIKU
        with self.add_claude() as claude, mock.patch(REQUEST, side_effect=[_done("Вітаю!")]):
            claude.return_value.create = mock.Mock(side_effect=RuntimeError("credit balance is too low"))
            self.assertEqual(self.turn("привіт")["content"], "Вітаю!")

    def test_no_reserve_key_gives_a_polite_reason(self):
        with mock.patch(REQUEST, side_effect=[_http(402, detail="Insufficient credit")]):
            reply = self.turn()
        self.assertIn("технічній паузі", reply["content"])
        self.conv.refresh_from_db()
        self.assertEqual(self.conv.messages.last().payload["error_kind"], "billing")

    def test_live_with_either_key(self):
        self.assertTrue(self.settings_obj.is_live)
        with override_settings(REPLICATE_API_TOKEN=None):
            self.assertFalse(self.settings_obj.is_live)
            self.settings_obj.api_key = "sk-ant-test"
            self.assertTrue(self.settings_obj.is_live)
            self.assertEqual(self.settings_obj.usable_models(), [HAIKU])

    def test_admin_shows_keys_and_failures_without_the_token(self):
        cache.set("assistant:paused:" + LUNA.replace("/", ":"), "billing", 60)
        admin = get_user_model().objects.create_superuser(email="a@example.com", password="x")
        self.client.force_login(admin)
        page = self.client.get("/admin/assistant/assistantsettings/1/change/")
        self.assertContains(page, "Основна: GPT-5.6 Luna через Replicate (збій: billing)")
        self.assertContains(page, "(немає ключа)")
        self.assertNotContains(page, "r8-test")
