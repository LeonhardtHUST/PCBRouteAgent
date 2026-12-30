"""Offline transport/acceptance tests. These are not measurements of a particular LLM."""
import copy
import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from route_agent.core.session import BoardSession
from route_agent.engines.sim.driver import SimDriver
from route_agent.exec.gateway import ToolGateway, openai_tools
from route_agent.exec.observation import PROFILE_LIMIT, render_observation
from route_agent.providers import LLMDetailed, OpenAIGlobalProvider, make_global_provider
from route_agent.schema.tasks import DetailedSubtask, StageSpec
from route_agent.testing.conformance import standard_sim_board


class ObservationTests(unittest.TestCase):
    def test_balanced_and_compact_return_counts_and_complete_rows(self):
        rows = [{"message": '层\\ "焊盘" \n' * 2, "i": i} for i in range(150)]
        source = {"ok": True, "errors": 48, "unconnected": 10, "count": 150, "violations": rows, "revision": 5}
        original = copy.deepcopy(source)
        for profile in ("balanced", "compact"):
            wire = render_observation("run_drc", source, profile)
            obs = json.loads(wire)
            self.assertLessEqual(len(wire.encode()), PROFILE_LIMIT[profile])
            self.assertEqual(obs["observation"], "partial")
            self.assertEqual(obs["context"]["errors"], 48)
            self.assertEqual(obs["context"]["revision"], 5)
            self.assertEqual(obs["counts"], {"violations": 150})
            preview = obs["prefix"]["violations"]
            self.assertGreater(len(preview), 0)
            self.assertLess(len(preview), len(rows))
            self.assertEqual(preview, rows[:len(preview)])
        self.assertEqual(json.loads(render_observation("run_drc", source, "full")), source)
        self.assertEqual(source, original)

    def test_scalar_overflow_preserves_refusal_and_stale_revision(self):
        source = {"ok": False, "reason": "大" * 10000, "expected": 7, "got": 6, "extra": "x" * 2000}
        out = json.loads(render_observation("route_to", source, "compact"))
        self.assertEqual(out["context"], {"ok": False, "expected": 7, "got": 6})
        self.assertEqual(out["omitted_fields"], 2)
        self.assertNotIn("ok", out)

    def test_non_json_payload_is_unavailable(self):
        for value in (float("nan"), float("inf"), object()):
            for profile in PROFILE_LIMIT:
                obs = json.loads(render_observation("inspect_net", {"x": value}, profile))
                self.assertEqual(obs["observation"], "unavailable")
                self.assertNotIn("ok", obs)

    def test_small_reads_are_lossless(self):
        for profile in PROFILE_LIMIT:
            d = {"reason": "过孔", "ok": False, "revision": 99}
            self.assertEqual(json.loads(render_observation("start_route", d, profile)), d)

    def test_real_loop_model_claim_cannot_complete_an_unconnected_edge(self):
        board = standard_sim_board()
        board["pads"].extend([{"ref": f"S{i}", "pad": "1", "net": "N2", "x": 7.0,
                               "y": 7.0 + i / 100, "w": 0.1, "h": 0.1} for i in range(50)])
        for profile in ("compact", "full"):
            with self.subTest(profile=profile):
                session = BoardSession(SimDriver(board))
                self.addCleanup(session.close)
                code = next(k for k, v in session.driver.nets().items() if v == "N1")
                gateway = ToolGateway(session, frozen_scope=[code])
                task = DetailedSubtask("E1", code, "N1", "A", "B",
                                       [{"x_mm": 2, "y_mm": 2, "layers": ["TOP"]}],
                                       [{"x_mm": 18, "y_mm": 2, "layers": ["TOP"]}],
                                       [StageSpec("S1", "TOP", [0, 0, 20, 20])], [], {}, {}, {})
                seen = []
                expected_tools = openai_tools(capabilities=session.capabilities())

                def respond(**kw):
                    self.assertEqual(kw["tools"], expected_tools)
                    if kw["messages"][-1]["role"] == "user":
                        calls = [NS(id="observe", function=NS(name="inspect_region", arguments='{"bbox":[0,0,20,20]}')),
                                 NS(id="stale", function=NS(name="delete_net_routing", arguments='{"net_codes":[1],"state_ref":-1}')),
                                 NS(id="frozen", function=NS(name="delete_net_routing", arguments=json.dumps({"net_codes": [code]})))]
                        message = NS(tool_calls=calls, content=None)
                    else:
                        seen.extend(json.loads(m["content"]) for m in kw["messages"] if isinstance(m, dict) and m["role"] == "tool")
                        message = NS(tool_calls=None, content='{"outcome":"done"}')
                    return NS(choices=[NS(message=message)])

                client = NS(chat=NS(completions=NS(create=respond)))
                det = LLMDetailed(gateway, lambda _: {"user": "route N1", "system": "test"},
                                  client=client, observation_profile=profile)
                report = det.run_task(task, None)
                self.assertEqual(report.outcome, "blocked")
                self.assertEqual(session.state.revision, 0)
                self.assertEqual(seen[1]["reason"], "stale state_ref")
                self.assertEqual(seen[2]["reason"], "frozen scope")
                if profile == "compact":
                    self.assertEqual(seen[0]["counts"]["pads"], len(board["pads"]))
                else:
                    self.assertEqual(len(seen[0]["pads"]), len(board["pads"]))

    def test_transport_never_discards_required_images(self):
        client = Mock()
        prov = OpenAIGlobalProvider(client=client, transport="text-json")
        with self.assertRaisesRegex(ValueError, "requires image"):
            prov.plan({"images": [{"view_id": "v", "data_base64": "AA=="}], "user": "task", "system": "test"})
        client.chat.completions.create.assert_not_called()
        with self.assertRaises(ValueError):
            make_global_provider("openai", transport="guess-model-name")

    def test_transport_shapes_and_strict_local_parser(self):
        for transport in ("text", "text-json", "vision-json", "vision-text"):
            with self.subTest(transport=transport):
                client = Mock()
                response = NS(choices=[NS(message=NS(content='{"plan_id":"p"}'))],
                              usage=NS(prompt_tokens=3, completion_tokens=2))
                client.chat.completions.create.return_value = response
                prov = OpenAIGlobalProvider(client=client, transport=transport)
                images = [{"view_id": "v", "data_base64": "AA=="}] if transport.startswith("vision-") else []
                bundle = {"images": images, "user": "task", "system": "test"}
                self.assertEqual(prov.plan(bundle)[0], {"plan_id": "p"})
                sent = client.chat.completions.create.call_args.kwargs
                self.assertEqual("response_format" in sent, transport.endswith("-json"))
                content = sent["messages"][1]["content"]
                if images:
                    self.assertEqual(content[-1]["image_url"]["url"], "data:image/png;base64,AA==")
                else:
                    self.assertEqual(content, "task")
                response.usage = None
                self.assertIsNone(prov.plan(bundle)[1]["prompt_tokens"])
                response.choices[0].message.content = "looks good"
                with self.assertRaises(ValueError):
                    prov.plan(bundle)

    def test_malformed_state_ref_never_reaches_the_engine(self):
        for profile in ("compact", "full"):
            session = BoardSession(SimDriver(standard_sim_board()))
            self.addCleanup(session.close)
            gateway = ToolGateway(session)
            detailed = LLMDetailed(gateway, None, observation_profile=profile)
            for malformed in (0.9, 0.0, None, False, True, "0", "not-a-revision", [], {}):
                with self.subTest(profile=profile, state_ref=malformed):
                    args = json.dumps({"net_codes": [], "state_ref": malformed})
                    _, out = detailed._tool_call("delete_net_routing", args)
                    self.assertFalse(out["ok"])
                    self.assertEqual(out["reason"], "invalid state_ref: expected integer")
                    self.assertEqual(session.state.revision, 0)
                    self.assertEqual(session.log.calls, 0)
                    self.assertFalse(json.loads(render_observation("delete_net_routing", out, profile))["ok"])
            # Optional remains optional; an actual matching integer is not rejected.
            for args in ({"net_codes": [], "state_ref": 0}, {"net_codes": []}):
                self.assertTrue(gateway.call("delete_net_routing", **args)["ok"])
            self.assertEqual(session.state.revision, 2)

    def test_profile_is_deployment_selected_and_validated(self):
        with patch.dict("os.environ", {"ROUTEAGENT_OBSERVATION_PROFILE": "bogus"}), self.assertRaises(ValueError):
            LLMDetailed(None, None)


if __name__ == "__main__":
    unittest.main()
