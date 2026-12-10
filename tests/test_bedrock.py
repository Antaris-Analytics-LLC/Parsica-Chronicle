"""Amazon Bedrock as a provider: the settings, the two addresses, the two ways to sign in, and what an error means.

Every request goes to a fake HTTP client in the test, through the real Anthropic SDK and its Bedrock clients, so
what is checked is what the SDK would send. No test reaches AWS or the network: every AWS_ and ANTHROPIC_ variable
is taken out of the environment for the test, AWS's files point at an empty temporary folder, and AWS's instance
metadata lookup is off. The AWS credentials below are made up and assembled from parts.
"""

import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from parsica_chronicle import extras, providers, settings
from parsica_chronicle.config import NO_KEY, ApiKey, ConfigError, Target
from parsica_chronicle.llm import (BedrockTransport, CallError, KeyRing, Link, ModelChain, NoKeys, claude_name,
                                   cost_usd, sdk_missing, transport_for)

from fakes import KEY_A
from helpers import make_config, temp_store_path
from test_settings import Run
from test_transports import Wire, anthropic_body

import anthropic

HAVE_BOTO3 = importlib.util.find_spec("boto3") is not None
REGION = "us-east-1"
RUNTIME = f"https://bedrock-runtime.{REGION}.amazonaws.com"
MANTLE = f"https://bedrock-mantle.{REGION}.api.aws/anthropic"
ACCESS = "".join(("AK", "IA", "TEST", "ONLY", "0000", "0000"))     # made up, in the shape of an access key id
SECRET = "".join(("test", "-only-", "s" * 30))
SCHEMA = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"], "additionalProperties": False}


def aws_env(test, **values):
    """For one test: os.environ without any AWS_ or ANTHROPIC_ variable, AWS's own files in an empty temporary
    folder, the instance metadata lookup off, and then *values*. Everything goes back when the test ends. The SDK
    keeps the sessions it signs with, so they are cleared too."""
    patcher = mock.patch.dict(os.environ)
    patcher.start()
    test.addCleanup(patcher.stop)
    for name in [name for name in os.environ if name.startswith(("AWS_", "ANTHROPIC_"))]:
        del os.environ[name]
    folder = tempfile.mkdtemp(prefix="chronicle-aws-")
    test.addCleanup(shutil.rmtree, folder, True)
    os.environ.update({"AWS_CONFIG_FILE": os.path.join(folder, "config"),
                       "AWS_SHARED_CREDENTIALS_FILE": os.path.join(folder, "credentials"),
                       "AWS_EC2_METADATA_DISABLED": "true", "HOME": folder, **values})
    for module in ("anthropic.lib.bedrock._auth", "anthropic.lib.aws._auth"):
        cached = getattr(sys.modules.get(module), "_get_session", None)
        if cached is not None and hasattr(cached, "cache_clear"):
            cached.cache_clear()
            test.addCleanup(cached.cache_clear)


def send(transport, *, key=KEY_A, model="us.anthropic.claude-haiku-5-5", effort="low"):
    return transport.create(api_key=key, model=model, effort=effort, max_tokens=4096, system="The system text",
                            user="The user text", schema=SCHEMA)


class SettingsTests(unittest.TestCase):
    def test_bedrock_needs_a_model_and_signs_in_with_aws_credentials_when_no_key_is_set(self):
        with self.assertRaises(ConfigError) as caught:
            make_config(CHRONICLE_PROVIDER="bedrock")
        self.assertIn("CHRONICLE_MODEL is not set", str(caught.exception))
        for name, wire in (("bedrock", "bedrock"), ("bedrock-mantle", "mantle")):
            with self.subTest(provider=name):
                config = make_config(CHRONICLE_PROVIDER=name, CHRONICLE_MODEL="us.anthropic.claude-haiku-5-5")
                [endpoint] = config.endpoints
                self.assertEqual((endpoint.provider, endpoint.wire, endpoint.base_url, endpoint.effort),
                                 (name, wire, None, "low"))
                self.assertEqual(endpoint.keys, (ApiKey("aws", NO_KEY),))   # the stand-in: AWS's own credentials
                self.assertEqual(config.fallback_models, ())

    def test_a_bedrock_api_key_in_the_environment_is_used(self):
        config = make_config(CHRONICLE_PROVIDER="bedrock", CHRONICLE_MODEL="anthropic.claude-haiku-5-5",
                             AWS_BEARER_TOKEN_BEDROCK=KEY_A, AWS_BEARER_TOKEN_BEDROCK_SPARE=KEY_A + "x")
        self.assertEqual([key.label for key in config.endpoints[0].keys], ["default", "spare"])

    def test_bedrock_can_be_a_fallback_and_its_ids_are_taken_as_typed(self):
        arn = "arn:aws:bedrock:us-east-1:000000000000:inference-profile/global.anthropic.claude-sonnet-5-5"
        config = make_config(CHRONICLE_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY_A,
                             CHRONICLE_FALLBACK_MODELS=f"bedrock=global.anthropic.claude-sonnet-5-5, "
                                                       f"bedrock-mantle=anthropic.claude-haiku-4-5-20251001-v1:0, "
                                                       f"bedrock={arn}")
        self.assertEqual(config.chain[1:], (Target("bedrock", "global.anthropic.claude-sonnet-5-5"),
                                            Target("bedrock-mantle", "anthropic.claude-haiku-4-5-20251001-v1:0"),
                                            Target("bedrock", arn)))
        bedrock = config.endpoint("bedrock")
        self.assertEqual(bedrock.keys, (ApiKey("bedrock/aws", NO_KEY),))     # a fallback's labels name its provider

    def test_an_address_of_its_own_is_a_setting_a_shell_can_hold(self):
        self.assertEqual(providers.PROVIDERS["bedrock-mantle"].base_url_var, "CHRONICLE_BEDROCK_MANTLE_BASE_URL")
        self.assertIn("CHRONICLE_BEDROCK_MANTLE_BASE_URL", settings.NAMES)
        config = make_config(CHRONICLE_PROVIDER="bedrock-mantle", CHRONICLE_MODEL="anthropic.claude-haiku-5-5",
                             CHRONICLE_BEDROCK_MANTLE_BASE_URL="https://vpce.example.test/anthropic")
        self.assertEqual(config.endpoints[0].base_url, "https://vpce.example.test/anthropic")
        with self.assertRaises(ConfigError):
            make_config(CHRONICLE_PROVIDER="bedrock", CHRONICLE_MODEL="anthropic.claude-haiku-5-5",
                        CHRONICLE_BEDROCK_BASE_URL="http://vpce.example.test")

    def test_no_price_is_assumed_on_bedrock(self):
        for name in ("bedrock", "bedrock-mantle"):
            self.assertIsNone(cost_usd("anthropic.claude-haiku-5-5", 1_000_000, 0, provider=name))
            self.assertIsNone(cost_usd("claude-haiku-5-5", 1_000_000, 0, provider=name))
            self.assertEqual(cost_usd("anthropic.claude-haiku-5-5", 1_000_000, 0, rate=(1.0, 5.0), provider=name), 1.0)

    def test_the_sdk_and_the_transport(self):
        self.assertIsNone(sdk_missing("bedrock"))
        self.assertEqual(providers.PROVIDERS["bedrock"].sdk, "anthropic")
        for name, mantle in (("bedrock", False), ("bedrock-mantle", True)):
            endpoint = make_config(CHRONICLE_PROVIDER=name, CHRONICLE_MODEL="anthropic.claude-haiku-5-5").endpoints[0]
            transport = transport_for(endpoint)
            self.assertIsInstance(transport, BedrockTransport)
            self.assertEqual(transport.mantle, mantle)


class NameTests(unittest.TestCase):
    def test_a_claude_model_is_known_however_a_provider_writes_it(self):
        for written, plain in (("claude-haiku-4-5", "claude-haiku-4-5"),
                               ("claude-haiku-4-5-20251001", "claude-haiku-4-5"),
                               ("anthropic.claude-haiku-4-5-20251001-v1:0", "claude-haiku-4-5"),
                               ("us.anthropic.claude-haiku-4-5-20251001-v1:0", "claude-haiku-4-5"),
                               ("global.anthropic.claude-sonnet-5-5", "claude-sonnet-5-5"),
                               ("apac.anthropic.claude-sonnet-4-5-20250929-v1:0", "claude-sonnet-4-5"),
                               ("anthropic.claude-opus-5-5", "claude-opus-5-5"),
                               ("gpt-6-luna", "gpt-6-luna"),
                               ("anthropic.not-claude", "anthropic.not-claude")):
            with self.subTest(written=written):
                self.assertEqual(claude_name(written), plain)


class WireTests(unittest.TestCase):
    def transport(self, answers, *, mantle=False, **env):
        aws_env(self, **({"AWS_REGION": REGION} | env))
        self.wire = Wire(anthropic, answers)
        return BedrockTransport(mantle=mantle, max_retries=0, client_options=self.wire.options)

    def test_the_model_call_api_with_a_key(self):
        transport = self.transport([(200, anthropic_body(text='{"a": 1}'))])
        reply = send(transport)
        [request] = self.wire.requests
        self.assertEqual(request["url"], f"{RUNTIME}/model/us.anthropic.claude-haiku-5-5/invoke")
        self.assertEqual(request["headers"]["authorization"], f"Bearer {KEY_A}")
        body = request["body"]
        self.assertEqual(body["anthropic_version"], "bedrock-2023-05-31")
        self.assertNotIn("model", body)                                      # it is in the address
        self.assertEqual(body["output_config"], {"format": {"type": "json_schema", "schema": SCHEMA}, "effort": "low"})
        self.assertEqual((reply.text, reply.stop_reason, reply.input_tokens), ('{"a": 1}', "end_turn", 800))

    def test_a_versioned_id_and_an_arn_go_in_the_address_and_haiku_4_5_is_sent_no_effort(self):
        transport = self.transport([(200, anthropic_body()), (200, anthropic_body())])
        send(transport, model="anthropic.claude-haiku-4-5-20251001-v1:0")
        arn = "arn:aws:bedrock:us-east-1:000000000000:inference-profile/global.anthropic.claude-sonnet-5-5"
        send(transport, model=arn)
        first, second = self.wire.requests
        self.assertEqual(first["path"], "/model/anthropic.claude-haiku-4-5-20251001-v1:0/invoke")
        self.assertNotIn("effort", first["body"]["output_config"])
        self.assertIn("inference-profile%2Fglobal.anthropic.claude-sonnet-5-5/invoke", second["url"])
        self.assertEqual(second["body"]["output_config"]["effort"], "low")

    def test_the_messages_api_with_a_key(self):
        transport = self.transport([(200, anthropic_body(text='{"a": 2}'))], mantle=True)
        reply = send(transport, model="anthropic.claude-haiku-5-5")
        [request] = self.wire.requests
        self.assertEqual(request["url"], f"{MANTLE}/v1/messages")
        self.assertEqual(request["headers"]["authorization"], f"Bearer {KEY_A}")
        self.assertEqual(request["body"]["model"], "anthropic.claude-haiku-5-5")
        self.assertEqual(request["body"]["output_config"]["effort"], "low")
        self.assertEqual(reply.text, '{"a": 2}')

    def test_an_address_of_its_own_is_used(self):
        aws_env(self, AWS_REGION=REGION)
        wire = Wire(anthropic, [(200, anthropic_body())])
        transport = BedrockTransport(base_url="https://vpce.example.test", max_retries=0, client_options=wire.options)
        send(transport)
        self.assertTrue(wire.requests[0]["url"].startswith("https://vpce.example.test/model/"))

    @unittest.skipUnless(HAVE_BOTO3, "boto3 is in the test extra; without it the signing path cannot be shown")
    def test_with_no_key_each_request_is_signed_with_aws_credentials(self):
        for mantle in (False, True):
            with self.subTest(mantle=mantle):
                transport = self.transport([(200, anthropic_body())], mantle=mantle,
                                           AWS_ACCESS_KEY_ID=ACCESS, AWS_SECRET_ACCESS_KEY=SECRET)
                send(transport, key=NO_KEY, model="anthropic.claude-haiku-5-5")
                [request] = self.wire.requests
                signed = request["headers"]["authorization"]
                self.assertTrue(signed.startswith(f"AWS4-HMAC-SHA256 Credential={ACCESS}/"), signed[:40])
                self.assertIn(f"/{REGION}/", signed)
                self.assertIn("x-amz-date", request["headers"])
                self.assertNotIn(NO_KEY, str(request["headers"]))              # the stand-in is never sent

    @unittest.skipUnless(HAVE_BOTO3, "boto3 is in the test extra; without it the signing path cannot be shown")
    def test_with_no_key_and_no_aws_credentials_it_says_so(self):
        for mantle in (False, True):
            with self.subTest(mantle=mantle):
                transport = self.transport([(200, anthropic_body())], mantle=mantle)
                with self.assertRaises(CallError) as caught:
                    send(transport, key=NO_KEY, model="anthropic.claude-haiku-5-5")
                self.assertEqual(caught.exception.kind, "key")
                self.assertIn("AWS's own credentials could not be found", str(caught.exception))
                self.assertEqual(self.wire.requests, [])                     # nothing unsigned was sent

    def test_without_boto3_it_says_what_to_install(self):
        blocked = {name: None for name in ("boto3", "botocore", "botocore.auth", "botocore.awsrequest")}
        for mantle in (False, True):
            with self.subTest(mantle=mantle):
                transport = self.transport([(200, anthropic_body())], mantle=mantle,
                                           AWS_ACCESS_KEY_ID=ACCESS, AWS_SECRET_ACCESS_KEY=SECRET)
                with mock.patch.dict(sys.modules, blocked), self.assertRaises(CallError) as caught:
                    send(transport, key=NO_KEY, model="anthropic.claude-haiku-5-5")
                self.assertEqual(caught.exception.kind, "key")
                self.assertIn(f"needs boto3, which is not installed ({extras.how('bedrock')}); or set a Bedrock API "
                              "key", str(caught.exception))
                self.assertIn("it comes with Chronicle's bedrock extra", str(caught.exception))
                self.assertEqual(self.wire.requests, [])

    def test_with_a_key_awss_library_is_not_needed(self):
        blocked = {name: None for name in ("boto3", "botocore", "botocore.auth", "botocore.awsrequest")}
        for mantle in (False, True):
            with self.subTest(mantle=mantle):
                transport = self.transport([(200, anthropic_body(text='{"a": 1}'))], mantle=mantle)
                with mock.patch.dict(sys.modules, blocked):
                    reply = send(transport, model="anthropic.claude-haiku-5-5")
                self.assertEqual(reply.text, '{"a": 1}')                     # the anthropic extra alone is enough
                [request] = self.wire.requests
                self.assertEqual(request["headers"]["authorization"], f"Bearer {KEY_A}")

    def test_without_the_sdk_itself_it_names_the_sdk_and_not_awss_library(self):
        for mantle in (False, True):
            with self.subTest(mantle=mantle):
                transport = self.transport([(200, anthropic_body())], mantle=mantle,
                                           AWS_ACCESS_KEY_ID=ACCESS, AWS_SECRET_ACCESS_KEY=SECRET)
                with mock.patch.dict(sys.modules, {"anthropic": None}), self.assertRaises(CallError) as caught:
                    send(transport, key=NO_KEY, model="anthropic.claude-haiku-5-5")
                self.assertEqual(caught.exception.kind, "key")
                self.assertIn(extras.not_installed("anthropic"), str(caught.exception))
                self.assertIn("the anthropic package is not installed (it comes with Chronicle's anthropic extra",
                              str(caught.exception))
                self.assertNotIn("boto3", str(caught.exception))
                self.assertEqual(self.wire.requests, [])

    def test_without_a_region_it_says_so(self):
        for mantle in (False, True):
            with self.subTest(mantle=mantle):
                aws_env(self)                                                # no AWS_REGION, and no profile
                wire = Wire(anthropic, [(200, anthropic_body())])
                transport = BedrockTransport(mantle=mantle, max_retries=0, client_options=wire.options)
                with self.assertRaises(CallError) as caught:
                    send(transport, model="anthropic.claude-haiku-5-5")
                self.assertEqual(caught.exception.kind, "key")
                self.assertIn("region", str(caught.exception).lower())
                self.assertEqual(wire.requests, [])


class ErrorTests(unittest.TestCase):
    def kind(self, status, message, *, mantle=False):
        aws_env(self, AWS_REGION=REGION)
        wire = Wire(anthropic, [(status, {"message": message})])
        transport = BedrockTransport(mantle=mantle, max_retries=0, client_options=wire.options)
        with self.assertRaises(CallError) as caught:
            send(transport, model="anthropic.claude-haiku-5-5")
        self.assertEqual(caught.exception.status, status)
        return caught.exception.kind

    def test_a_model_not_open_to_the_account_moves_on_and_a_refused_credential_sets_the_key_aside(self):
        for status, message, kind in (
                (403, "Not authorized to perform action due to private marketplace eligibility", "model"),
                (403, "You don't have access to the model with the specified model ID.", "model"),
                (403, "MPAgreementBeingCreated: try again after 15 minutes", "model"),
                (403, "The security token included in the request is invalid.", "key"),
                (403, "Signature expired: 20261122T000000Z is now earlier than 20261122T000500Z", "key"),
                (403, "Invalid API Key format: Must start with pre-defined prefix", "key"),
                (401, "Unauthorized", "key"),
                (404, "FTUFormNotFilled: Model use case details have not been submitted for this account.", "model"),
                (424, "ModelErrorException", "model"),
                (429, "ThrottlingException: Too many requests", "transient"),
                (503, "ServiceUnavailableException", "transient")):
            with self.subTest(status=status, message=message[:30]):
                self.assertEqual(self.kind(status, message), kind)

    def test_an_overload_on_the_messages_api_is_waited_out(self):
        self.assertEqual(self.kind(529, "Overloaded", mantle=True), "transient")
        self.assertEqual(self.kind(403, "Not authorized to perform action due to private marketplace eligibility",
                                   mantle=True), "model")

    def test_through_the_chain_a_refused_model_keeps_the_key_for_the_next_model(self):
        aws_env(self, AWS_REGION=REGION)
        wire = Wire(anthropic, [(403, {"message": "Not authorized to perform action due to private marketplace "
                                                  "eligibility"}),
                                (200, anthropic_body(text='{"a": 3}'))])
        transport = BedrockTransport(max_retries=0, client_options=wire.options)
        ring = KeyRing((ApiKey("default", KEY_A),))
        attempts = []
        chain = ModelChain(on_attempt=attempts.append, links=(
            Link("global.anthropic.claude-fable-5-2", "global.anthropic.claude-fable-5-2", transport, ring, "low",
                 "bedrock"),
            Link("us.anthropic.claude-sonnet-5-5", "us.anthropic.claude-sonnet-5-5", transport, ring, "low",
                 "bedrock")))
        result = chain.run(system="s", user="u", schema=SCHEMA, max_tokens=10, validate=lambda data: data)
        self.assertEqual(result.data, {"a": 3})
        self.assertEqual([a.outcome for a in attempts], ["error", "ok"])
        self.assertEqual(ring.enabled, 1)                                    # the key was never set aside
        self.assertEqual(wire.requests[1]["path"], "/model/us.anthropic.claude-sonnet-5-5/invoke")

    def test_a_refused_credential_ends_the_chain_on_that_provider(self):
        aws_env(self, AWS_REGION=REGION)
        wire = Wire(anthropic, [(403, {"message": "The security token included in the request is invalid."})])
        ring = KeyRing((ApiKey("default", KEY_A),))
        chain = ModelChain(on_attempt=lambda attempt: None, links=(
            Link("a", "anthropic.claude-haiku-5-5", BedrockTransport(max_retries=0, client_options=wire.options),
                 ring, "low", "bedrock"),))
        with self.assertRaises(NoKeys):                                     # no key left: nothing more to try
            chain.run(system="s", user="u", schema=SCHEMA, max_tokens=10, validate=lambda data: data)
        self.assertEqual(ring.enabled, 0)


class CommandTests(unittest.TestCase):
    def test_settings_say_where_bedrock_signs_in_from(self):
        run = Run(temp_store_path())
        code, out, _err = run("settings", CHRONICLE_PROVIDER="bedrock", CHRONICLE_MODEL="anthropic.claude-haiku-5-5")
        self.assertEqual(code, 0)
        self.assertIn("Amazon Bedrock (AWS_BEARER_TOKEN_BEDROCK): not set, so AWS's own credentials are used", out)
        code, out, _err = run("settings", CHRONICLE_PROVIDER="bedrock", CHRONICLE_MODEL="anthropic.claude-haiku-5-5",
                              AWS_BEARER_TOKEN_BEDROCK=KEY_A)
        self.assertIn("Amazon Bedrock (AWS_BEARER_TOKEN_BEDROCK): set in the environment", out)
        self.assertNotIn(KEY_A, out)


if __name__ == "__main__":
    unittest.main()
