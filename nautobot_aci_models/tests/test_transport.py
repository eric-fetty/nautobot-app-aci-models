"""Live transport behavior against scripted HTTP responses (no network)."""

from __future__ import annotations

import json
from email.utils import format_datetime
from types import SimpleNamespace
from unittest import mock

import requests
from django.test import override_settings
from django.utils import timezone
from nautobot.apps.testing import TestCase
from nautobot.extras.models import ExternalIntegration, Secret, SecretsGroup, SecretsGroupAssociation

from nautobot_aci_models.adapters import APIC_DATASET_CLASSES, get_adapter
from nautobot_aci_models.services import transport as transport_module
from nautobot_aci_models.services.transport import (
    ApicHttpsTransport,
    ApicWriteTransport,
    ChangeRejectedError,
    NexusDashboardHttpsTransport,
    TransportCredentials,
    TransportError,
    resolve_datasets,
    resolve_integration_credentials,
    validate_scope,
)


class FakeResponse:
    """Minimal streaming ``requests`` response."""

    def __init__(self, body: object, status: int = 200, headers: dict | None = None) -> None:
        self.status_code = status
        self.headers = headers or {}
        self._raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.raw = SimpleNamespace(read=lambda size, decode_content: self._raw[:size])

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def iter_content(self, chunk_size: int) -> list[bytes]:
        """Return the body in chunks."""
        return [self._raw[i : i + chunk_size] for i in range(0, len(self._raw), chunk_size)]


def integration(host: str = "apic1", **extra: object) -> SimpleNamespace:
    """Build an integration with default settings."""
    values = {"verify_ssl": True, "ca_file_path": "", "timeout": 30, "extra_config": None, **extra}
    return SimpleNamespace(remote_url=f"https://{host}.example.com", secrets_group=None, **values)


def objects(count: int, start: int = 0) -> list[dict]:
    """Build distinct APIC objects."""
    return [{"fvTenant": {"attributes": {"dn": f"uni/tn-{start + i}"}}} for i in range(count)]


TOP_SYSTEM = {"totalCount": "1", "imdata": [{"topSystem": {"attributes": {"fabricDomain": "east", "version": "6.1"}}}]}


class TransportTestCase(TestCase):
    """Route every request to ``self.respond`` and record it."""

    def setUp(self) -> None:
        super().setUp()
        self.calls: list[tuple[str, str, dict]] = []
        self.pages: list[object] = []

        def _request(_session: object, method: str, url: str, **kwargs: object) -> FakeResponse:
            self.calls.append((method, url, kwargs))
            result = self.respond(method, url)
            if isinstance(result, Exception):
                raise result
            return result if isinstance(result, FakeResponse) else FakeResponse(result)

        for target, replacement in (
            ("requests.Session.request", _request),
            ("nautobot_aci_models.services.transport.time.sleep", mock.Mock()),
            (
                "nautobot_aci_models.services.transport.resolve_integration_credentials",
                lambda _integration: TransportCredentials("user", "pass"),
            ),
        ):
            patcher = mock.patch(target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def respond(self, method: str, url: str) -> object:
        """Answer login and identity, then serve ``self.pages`` in order."""
        if method == "POST":
            return {"token": "t", "imdata": []}
        if "topSystem" in url:
            return TOP_SYSTEM
        if self.pages:
            return self.pages.pop(0)
        return {"totalCount": "0", "imdata": []}

    def assert_code(self, code: str, call: object) -> None:
        """Assert that ``call`` raises a ``TransportError`` with ``code``."""
        with self.assertRaises(TransportError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)

    def urls(self, method: str = "GET") -> list[str]:
        """Return requested URLs without their host."""
        return [url.split(".example.com", 1)[1] for verb, url, _ in self.calls if verb == method]


class ApicWriteTests(TransportTestCase):
    """The client that changes the fabric."""

    PATH = "/api/mo/uni/tn-shop.json"

    def send(self, outcome: object) -> int:
        """Send one request that gets ``outcome``, and return how many times it was sent."""
        original = self.respond
        self.respond = lambda method, url: outcome if self.PATH in url else original(method, url)
        try:
            ApicWriteTransport([integration()]).send(self.PATH, {"fvTenant": {}})
        finally:
            sent = self.urls("POST").count(self.PATH)
            self.assertEqual(sent, 1, "A configuration request must never be repeated.")
        return sent

    def test_refusal_carries_the_controllers_explanation(self) -> None:
        body = {"imdata": [{"error": {"attributes": {"code": "120", "text": "Invalid VLAN"}}}]}
        with self.assertRaises(ChangeRejectedError) as caught:
            self.send(FakeResponse(body, 400))
        self.assertEqual(caught.exception.message, "Invalid VLAN")
        self.calls.clear()
        with self.assertRaises(ChangeRejectedError):
            self.send(FakeResponse(b"<html>", 400))

    def test_unclear_outcomes_are_not_retried_or_reported_as_refusals(self) -> None:
        for outcome in (requests.ReadTimeout("slow"), FakeResponse({}, 503)):
            self.calls.clear()
            with self.subTest(outcome=outcome), self.assertRaises(TransportError) as caught:
                self.send(outcome)
            self.assertNotIsInstance(caught.exception, ChangeRejectedError)


class ApicTransportTests(TransportTestCase):
    """APIC class queries."""

    def test_dataset_reads_its_mapped_classes_with_one_login(self) -> None:
        client = ApicHttpsTransport([integration()])
        client.fetch_dataset_pages("tenant")
        client.close()
        requested = [url.split("/api/class/")[1].split(".json")[0] for url in self.urls() if "topSystem" not in url]
        self.assertEqual(tuple(requested), APIC_DATASET_CLASSES["tenant"])
        self.assertEqual(self.urls("POST"), ["/api/aaaLogin.json", "/api/aaaLogout.json"])

    def test_tenant_scope_limits_the_query(self) -> None:
        ApicHttpsTransport([integration()]).fetch_dataset_pages("policy", scope_filter="tenant:shop")
        queries = [url for url in self.urls() if "topSystem" not in url]
        self.assertTrue(all(url.startswith("/api/mo/uni/tn-shop.json?query-target=subtree") for url in queries))

    def test_complete_pagination_is_accepted(self) -> None:
        self.pages = [{"totalCount": "3", "imdata": objects(2)}, {"totalCount": "3", "imdata": objects(1, 2)}]
        pages = ApicHttpsTransport([integration()]).fetch_dataset_pages("tenant", page_size=2)
        self.assertEqual(sum(len(p["imdata"]) for p in pages), 3)

    def test_incomplete_results_are_rejected(self) -> None:
        cases = {
            "INCOMPLETE_RESULT": [
                {"totalCount": "5000", "imdata": objects(1)},
                {"totalCount": "5000", "imdata": []},
            ],
            "COUNT_DRIFT": [{"totalCount": "4", "imdata": objects(2)}, {"totalCount": "3", "imdata": objects(2, 2)}],
            "DUPLICATE_OBJECT": [
                {"totalCount": "3", "imdata": objects(2)},
                {"totalCount": "3", "imdata": objects(1)},
            ],
            "MALFORMED_RESPONSE": [{"totalCount": "abc", "imdata": objects(1)}],
        }
        for code, pages in cases.items():
            with self.subTest(code=code):
                self.pages = list(pages)
                self.assert_code(
                    code, lambda: ApicHttpsTransport([integration()]).fetch_dataset_pages("tenant", page_size=2)
                )

    def test_page_limit_fails_the_read(self) -> None:
        self.pages = [{"totalCount": "99", "imdata": objects(1, i)} for i in range(3)]
        with mock.patch.object(transport_module, "MAX_PAGES_PER_PARTITION", 2):
            self.assert_code(
                "PAGE_LIMIT_EXCEEDED", lambda: ApicHttpsTransport([integration()]).fetch_dataset_pages("tenant")
            )

    def test_connection_reports_what_the_apic_calls_its_fabric(self) -> None:
        attributes = {"fabricDomain": "East DC", "version": "6.0(9d)", "fabricId": "7"}
        self.respond = lambda method, url: {"totalCount": "1", "imdata": [{"topSystem": {"attributes": attributes}}]}
        result = ApicHttpsTransport([integration()]).test_connection()
        self.assertEqual((result["identity"], result["version"], result["fabric_id"]), ("East DC", "6.0(9d)", 7))

    def test_identity_must_be_reported_and_match(self) -> None:
        self.assert_code(
            "IDENTITY_MISMATCH", ApicHttpsTransport([integration()], expected_identity="west").test_connection
        )
        self.respond = lambda method, url: {"totalCount": "0", "imdata": []}
        self.assert_code(
            "IDENTITY_UNAVAILABLE", ApicHttpsTransport([integration()], expected_identity="east").test_connection
        )

    def test_unreachable_peer_falls_over_but_rejected_login_does_not(self) -> None:
        original = self.respond
        self.respond = lambda method, url: (
            requests.ConnectionError("down") if "apic1" in url else original(method, url)
        )
        client = ApicHttpsTransport([integration(), integration("apic2")])
        client.fetch_dataset_pages("tenant")
        self.assertTrue(self.calls[-1][1].startswith("https://apic2."))

        self.calls.clear()
        self.respond = lambda method, url: FakeResponse({}, status=401)
        self.assert_code("UNAUTHORIZED", ApicHttpsTransport([integration(), integration("apic2")]).test_connection)
        self.assertFalse(any("apic2" in url for _, url, _ in self.calls))

    def login_names(self) -> list[str]:
        """Return the username sent with each login."""
        return [
            kwargs["json"]["aaaUser"]["attributes"]["name"] for _, url, kwargs in self.calls if "aaaLogin.json" in url
        ]

    def refuse_logins(self, status: int, accepted: str = "", domains: object = None) -> None:
        """Refuse every login with ``status`` except the one for ``accepted``."""
        original = super().respond

        def _respond(method: str, url: str) -> object:
            if "aaaLogin.json" in url and self.login_names()[-1] != accepted:
                return FakeResponse({}, status)
            if "aaaListDomains" in url:
                return domains or {"imdata": []}
            return original(method, url)

        self.respond = _respond

    def test_login_falls_back_to_a_local_account(self) -> None:
        listed = {"imdata": [{"name": "TACACS"}, {"name": "LOCAL"}, {"name": "DefaultAuth"}]}
        for domains, local in (
            (listed, "apic:LOCAL\\user"),
            ({"imdata": [{"name": "TACACS"}]}, "apic:fallback\\user"),
            (FakeResponse({}, 403), "apic:fallback\\user"),
        ):
            with self.subTest(local=local, domains=domains):
                self.calls.clear()
                self.refuse_logins(401, accepted=local, domains=domains)
                client = ApicHttpsTransport([integration()])
                client.test_connection()
                self.assertEqual(self.login_names(), ["user", local])

                with mock.patch.object(transport_module, "SESSION_REFRESH_SECONDS", -1):
                    client.read_tree("uni/tn-shop")
                self.assertEqual(self.login_names(), ["user", local, local])

    def test_login_refused_everywhere_stops_after_the_local_attempt(self) -> None:
        self.refuse_logins(401)
        self.assert_code("UNAUTHORIZED", ApicHttpsTransport([integration(), integration("apic2")]).test_connection)
        self.assertEqual(self.login_names(), ["user", "apic:fallback\\user"])

    def test_local_fallback_needs_a_401_and_a_username_without_a_domain(self) -> None:
        for status, username in ((403, "user"), (503, "user"), (401, "apic:corp\\user")):
            with (
                self.subTest(status=status, username=username),
                mock.patch.object(
                    transport_module,
                    "resolve_integration_credentials",
                    lambda _integration, name=username: TransportCredentials(name, "pass"),
                ),
            ):
                self.calls.clear()
                self.refuse_logins(status)
                with self.assertRaises(TransportError):
                    ApicHttpsTransport([integration()]).test_connection()
                self.assertEqual(self.login_names(), [username])

    def test_retry_after_accepts_seconds_and_dates(self) -> None:
        for header in ("3", format_datetime(timezone.now()), "nonsense"):
            with self.subTest(header=header):
                self.pages = [FakeResponse({}, 503, {"Retry-After": header})]
                ApicHttpsTransport([integration()]).fetch_dataset_pages("tenant")

    def test_oversized_response_is_stopped(self) -> None:
        self.pages = [b"x" * 200]
        self.pages = [FakeResponse(b"x" * 200)]
        with mock.patch.object(transport_module, "MAX_PAGE_BYTES", 150):
            self.assert_code(
                "PAGE_TOO_LARGE", lambda: ApicHttpsTransport([integration()]).fetch_dataset_pages("tenant")
            )

    def test_integration_tls_and_timeout_settings_are_used(self) -> None:
        ApicHttpsTransport([integration(ca_file_path="/etc/ca.pem", timeout=12)]).test_connection()
        self.assertEqual(self.calls[-1][2]["verify"], "/etc/ca.pem")
        self.assertEqual(self.calls[-1][2]["timeout"][1], 12)

        insecure = [integration(verify_ssl=False)]
        with override_settings(DEBUG=False):
            self.assert_code("TLS_VERIFICATION_REQUIRED", ApicHttpsTransport(insecure).test_connection)
        with override_settings(DEBUG=True):
            ApicHttpsTransport(insecure).test_connection()
        self.assertIs(self.calls[-1][2]["verify"], False)


class NexusDashboardTransportTests(TransportTestCase):
    """NDO and Unified Nexus Dashboard use their own login and paths."""

    def test_paths_for_each_product(self) -> None:
        for profile, dataset, path in (
            ("ndo-4.4", "schemas", "/mso/api/v1/schemas"),
            ("nd-4.2.1", "fabrics", "/api/v1/manage/fabrics"),
        ):
            with self.subTest(profile=profile):
                self.calls.clear()
                self.pages = [{"version": "4.4.1"}, {dataset: [{"id": "1"}]}]
                client = NexusDashboardHttpsTransport([integration("nd")], adapter_profile=profile)
                self.assertEqual(client.fetch_dataset_pages(dataset), [{dataset: [{"id": "1"}]}])
                client.close()
                self.assertEqual(self.urls("POST"), ["/login", "/logout"])
                self.assertEqual(self.urls()[-1], path)

    def test_missing_collection_is_not_treated_as_empty(self) -> None:
        self.pages = [{"version": "4.4.1"}, {"error": "denied"}]
        client = NexusDashboardHttpsTransport([integration("nd")], adapter_profile="ndo-4.4")
        self.assert_code("MALFORMED_RESPONSE", lambda: client.fetch_dataset_pages("sites"))


class RequestValidationTests(TestCase):
    """Credentials, datasets and scopes."""

    def test_credentials_resolve_from_a_real_secrets_group(self) -> None:
        group = SecretsGroup.objects.create(name="aci")
        for secret_type in ("username", "password"):
            secret = Secret.objects.create(
                name=secret_type, provider="environment-variable", parameters={"variable": f"ACI_{secret_type}"}
            )
            SecretsGroupAssociation.objects.create(
                secrets_group=group, secret=secret, access_type="HTTP(S)", secret_type=secret_type
            )
        target = ExternalIntegration.objects.create(
            name="apic", remote_url="https://apic.example.com", secrets_group=group
        )
        with mock.patch.dict("os.environ", {"ACI_username": "reader", "ACI_password": "s3cret"}):
            self.assertEqual(resolve_integration_credentials(target), TransportCredentials("reader", "s3cret"))
        with self.assertRaises(TransportError) as caught:
            resolve_integration_credentials(target)
        self.assertEqual(caught.exception.code, "SECRET_PROVIDER_ERROR")

    def test_dataset_and_scope_rules(self) -> None:
        apic = get_adapter("apic-6.1")
        self.assertEqual(resolve_datasets(apic, ["all"], None), list(APIC_DATASET_CLASSES))
        self.assertEqual(validate_scope(apic, ["tenant"], "tenant:shop"), "shop")
        for call in (
            lambda: resolve_datasets(apic, [], ["fvTenant"]),
            lambda: resolve_datasets(apic, ["tenant"], ["access"]),
            lambda: validate_scope(apic, ["tenant"], "tenant:a/../b"),
            lambda: validate_scope(apic, ["inventory"], "tenant:shop"),
        ):
            with self.assertRaises(TransportError):
                call()
