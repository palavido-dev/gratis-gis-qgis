# SPDX-License-Identifier: AGPL-3.0-or-later
"""Browse by group, the real Shared folder, and Restore to a time.

The Browser nodes are exercised against the same QGIS stubs the other
tree tests use. The portal calls are faked at the seams the nodes use
(``get_client``, ``list_items``, ``stored_session_state``).
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from gratisgis_client import AuthError, PortalError, SignInExpiredError
from gratisgis_client.endpoints.groups import GroupSummary
from gratisgis_client.models.item import ItemSummary
from tests.plugin.conftest import ProfileFactory
from tests.plugin.test_browser_tree_nodes import _Store, items_mod  # noqa: F401

_NOW = datetime(2026, 8, 15, tzinfo=timezone.utc)


def _item(item_id: str, title: str, type_: str = "data_layer", owner: str = "other") -> ItemSummary:
    return ItemSummary(
        id=item_id, type=type_, title=title, access="private", owner_id=owner,
        org_id="org-1", created_at=_NOW, updated_at=_NOW,
    )


def _texts(children: list[Any]) -> list[str]:
    return [str(getattr(c, "_name", None) or c.ctor_args[2]) for c in children]


@pytest.fixture
def signed_in(items_mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> ModuleType:  # noqa: F811
    monkeypatch.setattr(items_mod, "stored_session_state", lambda _p: "signed-in")
    return items_mod


class TestGroupsNode:
    def test_each_group_the_caller_can_see_becomes_a_folder(
        self, signed_in: ModuleType, profile_factory: ProfileFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        profile = profile_factory(user_id="u1")
        client = SimpleNamespace(
            groups=SimpleNamespace(
                list=lambda: [GroupSummary("g2", "Roads"), GroupSummary("g1", "Assessors"), GroupSummary("g9", "Public club")],
                my_group_ids=lambda _u: {"g1", "g2"},
            )
        )
        monkeypatch.setattr(signed_in, "get_client", lambda _p: client)
        node = signed_in.GroupsItem(None, _Store({profile.name: profile}), profile.name)
        kids = node.createChildren()
        assert _texts(kids) == ["Assessors", "Roads"]
        assert kids[0].path().endswith("/groups/g1")

    def test_no_groups_says_so(
        self, signed_in: ModuleType, profile_factory: ProfileFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        profile = profile_factory(user_id="u1")
        client = SimpleNamespace(groups=SimpleNamespace(list=lambda: [], my_group_ids=lambda _u: set()))
        monkeypatch.setattr(signed_in, "get_client", lambda _p: client)
        node = signed_in.GroupsItem(None, _Store({profile.name: profile}), profile.name)
        assert _texts(node.createChildren()) == ["You are not in any groups."]

    def test_a_sign_in_without_a_user_id_asks_to_sign_in_again(
        self, signed_in: ModuleType, profile_factory: ProfileFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        profile = profile_factory(user_id="")
        node = signed_in.GroupsItem(None, _Store({profile.name: profile}), profile.name)
        assert "Sign in again to see your groups" in _texts(node.createChildren())[0]

    def test_a_cut_short_list_gets_a_last_row(
        self, signed_in: ModuleType, profile_factory: ProfileFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert signed_in._truncation_row(None, False) == []
        assert "Showing the first" in _texts(signed_in._truncation_row(None, True))[0]

    def test_signed_out_reads_as_a_state_not_an_error(
        self, items_mod: ModuleType, profile_factory: ProfileFactory  # noqa: F811
    ) -> None:
        node = items_mod.GroupsItem(None, _Store({}), "demo")
        assert _texts(node.createChildren()) == ["Not signed in."]

    def test_a_failed_load_is_a_row_not_a_crash(
        self, signed_in: ModuleType, profile_factory: ProfileFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        profile = profile_factory(user_id="u1")

        def boom() -> list[GroupSummary]:
            raise RuntimeError("down")

        monkeypatch.setattr(signed_in, "get_client", lambda _p: SimpleNamespace(groups=SimpleNamespace(list=boom, my_group_ids=lambda _u: {"g1"})))
        node = signed_in.GroupsItem(None, _Store({profile.name: profile}), profile.name)
        assert _texts(node.createChildren()) == ["Failed to load: down"]


class TestGroupFolder:
    def _folder(self, mod: ModuleType, profile: Any) -> Any:
        return mod._GroupItem(None, _Store({profile.name: profile}), profile.name, "g1", "Assessors")

    def test_it_asks_the_portal_for_that_groups_items_and_groups_them_by_type(
        self, signed_in: ModuleType, profile_factory: ProfileFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        profile = profile_factory()
        asked: list[dict[str, Any]] = []

        def fake_list(_p: Any, **kw: Any) -> list[ItemSummary]:
            asked.append(kw)
            return [
                _item("1", "Parcels"),
                _item("2", "County map", "map"),
                _item("3", "A form", "form"),  # QGIS cannot use it
            ]

        monkeypatch.setattr(signed_in, "list_items", fake_list)
        kids = self._folder(signed_in, profile).createChildren()
        assert asked == [{"shared_with_group_id": "g1"}]
        assert len(kids) == 2  # Maps and Data layers; the form is left out

    def test_an_empty_group_says_so(
        self, signed_in: ModuleType, profile_factory: ProfileFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(signed_in, "list_items", lambda *_a, **_k: [])
        kids = self._folder(signed_in, profile_factory()).createChildren()
        assert _texts(kids) == ["Nothing has been shared with this group."]

    @pytest.mark.parametrize(
        ("exc", "expected"),
        [
            (SignInExpiredError("x"), "Your sign-in has expired. Sign in again from Manage GratisGIS connections."),
            (AuthError("Portal said no", status=403), "Failed to load: Portal said no"),
            (AuthError("net", status=None), "Couldn't reach the portal to check your sign-in. Check your connection, then refresh."),
        ],
    )
    def test_failures_read_like_the_scope_folders(
        self, exc: Exception, expected: str, signed_in: ModuleType, profile_factory: ProfileFactory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def boom(*_a: Any, **_k: Any) -> list[ItemSummary]:
            raise exc

        monkeypatch.setattr(signed_in, "list_items", boom)
        kids = self._folder(signed_in, profile_factory()).createChildren()
        assert _texts(kids) == [expected]


class TestSharedFolder:
    def test_it_uses_the_portals_own_shared_with_me_answer(self) -> None:
        from gratisgis_qgis.browser.buckets import BucketKind, filter_for_bucket

        # A private item shared directly with me: the old guess would miss it.
        items = [
            _item("a", "Shared private"),
            _item("b", "Not shared with me"),
            _item("c", "Mine", owner="me"),
        ]
        out = filter_for_bucket(items, BucketKind.SHARED, caller_id="me", shared_ids=["a", "c"])
        assert [i.id for i in out] == ["a"]  # not mine, and shared

    def test_without_the_portals_answer_the_old_guess_stays(self) -> None:
        from gratisgis_qgis.browser.buckets import BucketKind, filter_for_bucket

        org = _item("o", "Org item")
        org = ItemSummary(**{**org.__dict__, "access": "org"})
        out = filter_for_bucket([org], BucketKind.SHARED, caller_id="me")
        assert [i.id for i in out] == ["o"]

    def test_a_portal_without_the_route_falls_back_and_an_ended_sign_in_does_not(
        self, items_mod: ModuleType, profile_factory: ProfileFactory, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        def no_route() -> list[str]:
            raise PortalError("not found", status=404)

        monkeypatch.setattr(
            items_mod, "get_client",
            lambda _p: SimpleNamespace(items=SimpleNamespace(shared_with_me_ids=no_route)),
        )
        assert items_mod._shared_with_me_ids(profile_factory()) is None

        def expired() -> list[str]:
            raise SignInExpiredError("ended")

        monkeypatch.setattr(
            items_mod, "get_client",
            lambda _p: SimpleNamespace(items=SimpleNamespace(shared_with_me_ids=expired)),
        )
        with pytest.raises(SignInExpiredError):
            items_mod._shared_with_me_ids(profile_factory())


class TestRestoreToATime:
    def _client(self, result: Any) -> Any:
        def available(_i: str, _l: str) -> bool:
            if isinstance(result, Exception):
                raise result
            return bool(result)

        return SimpleNamespace(items=SimpleNamespace(restore_available=available))

    def test_it_opens_when_the_portal_says_available(self, items_mod: ModuleType) -> None:  # noqa: F811
        assert items_mod.restore_problem(self._client(True), "i", "l", "Parcels") is None

    def test_a_portal_with_the_feature_off_or_too_old_says_so(self, items_mod: ModuleType) -> None:  # noqa: F811
        for result in (False, PortalError("nf", status=404)):
            msg = items_mod.restore_problem(self._client(result), "i", "l", "Parcels")
            assert msg == items_mod.RESTORE_NOT_AVAILABLE
        assert "switched on" in items_mod.RESTORE_NOT_AVAILABLE

    def test_anyone_but_the_owner_or_an_admin_is_told_so(self, items_mod: ModuleType) -> None:  # noqa: F811
        msg = items_mod.restore_problem(self._client(PortalError("no", status=403)), "i", "l", "Parcels")
        assert msg == (
            'Only the owner of "Parcels" or a portal administrator can restore it to an earlier time.'
        )

    def test_another_failure_is_not_swallowed(self, items_mod: ModuleType) -> None:  # noqa: F811
        with pytest.raises(PortalError):
            items_mod.restore_problem(self._client(PortalError("boom", status=500)), "i", "l", "P")

    def test_the_page_url_names_the_item_and_layer(self, items_mod: ModuleType) -> None:  # noqa: F811
        url = items_mod.restore_page_url("https://p.example/", "abc", "my layer")
        assert url == "https://p.example/items/abc/restore?layer=my%20layer"


class TestClientCalls:
    def test_list_passes_the_group_filter(self) -> None:
        from gratisgis_client.endpoints.items import ItemsEndpoint

        seen: list[dict[str, Any]] = []

        def request_json(_m: str, p: str, params: dict[str, Any] | None = None, **_k: Any) -> list[Any]:
            seen.append({"p": p, **(params or {})})
            return []

        http = SimpleNamespace(request_json=request_json)
        ItemsEndpoint(http).list(shared_with_group_id="g1", types=["map"])  # type: ignore[arg-type]
        assert seen[0]["sharedWithGroupId"] == "g1" and seen[0]["p"] == "/items"

    def test_shared_with_me_returns_ids_and_tolerates_odd_rows(self) -> None:
        from gratisgis_client.endpoints.items import ItemsEndpoint

        http = SimpleNamespace(request_json=lambda *a, **k: [{"id": "a"}, {"title": "x"}, "junk", {"id": "b"}])
        assert ItemsEndpoint(http).shared_with_me_ids() == ["a", "b"]  # type: ignore[arg-type]

    def test_restore_available_reads_the_flag(self) -> None:
        from gratisgis_client.endpoints.items import ItemsEndpoint

        assert ItemsEndpoint(SimpleNamespace(request_json=lambda *a, **k: {"available": True})).restore_available("i", "l")  # type: ignore[arg-type]
        assert not ItemsEndpoint(SimpleNamespace(request_json=lambda *a, **k: {"available": False})).restore_available("i", "l")  # type: ignore[arg-type]
        assert not ItemsEndpoint(SimpleNamespace(request_json=lambda *a, **k: None)).restore_available("i", "l")  # type: ignore[arg-type]


class TestPagingAndEscaping:
    def test_my_group_ids_reads_the_user_row(self) -> None:
        from gratisgis_client.endpoints.groups import GroupsEndpoint

        http = SimpleNamespace(
            request_json=lambda m, p, params=None: [{"groupIds": ["a", "b"]}]
        )
        assert GroupsEndpoint(http).my_group_ids("u1") == {"a", "b"}  # type: ignore[arg-type]

    def test_the_restore_check_escapes_its_ids(self) -> None:
        from gratisgis_client.endpoints.items import ItemsEndpoint

        seen: list[str] = []
        def call(_m: str, path: str, **_kw: Any) -> dict[str, bool]:
            seen.append(path)
            return {"available": True}

        http = SimpleNamespace(request_json=call)
        ItemsEndpoint(http).restore_available("i/1", "pump stations")  # type: ignore[arg-type]
        assert seen == ["/items/i%2F1/layers/pump%20stations/restore/available"]

    def test_the_list_sends_an_offset_not_a_cursor(self) -> None:
        from gratisgis_client.endpoints.items import ItemsEndpoint

        seen: list[dict[str, Any]] = []

        def call(_m: str, _path: str, params: dict[str, Any] | None = None, **_kw: Any) -> list[Any]:
            seen.append(params or {})
            return []

        http = SimpleNamespace(request_json=call)
        ItemsEndpoint(http).list(limit=10, offset=20)  # type: ignore[arg-type]
        assert seen[0]["offset"] == 20 and "cursor" not in seen[0]
