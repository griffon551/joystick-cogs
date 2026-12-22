import unittest

import stubs

stubs.install()

from joystickroles.util import (  # noqa: E402
    extract_tier,
    extract_username,
    merge_subscribers,
    new_link_code,
    normalize_tier,
    normalize_username,
    parse_auth_input,
    parse_link_command,
    plan_roles,
)


class NormalizeTests(unittest.TestCase):
    def test_username(self):
        self.assertEqual(normalize_username("  @SomeViewer "), "someviewer")
        self.assertIsNone(normalize_username(""))
        self.assertIsNone(normalize_username(None))
        self.assertIsNone(normalize_username(5))

    def test_tier(self):
        self.assertEqual(normalize_tier(" Gold "), "gold")
        self.assertEqual(normalize_tier(2), "2")
        self.assertIsNone(normalize_tier(True))
        self.assertIsNone(normalize_tier(None))
        self.assertIsNone(normalize_tier("  "))
        self.assertIsNone(normalize_tier({"a": 1}))


class LinkCodeTests(unittest.TestCase):
    def test_code_shape_and_uniqueness(self):
        codes = {new_link_code() for _ in range(200)}
        self.assertEqual(len(codes), 200)
        for code in codes:
            self.assertRegex(code, r"^[A-HJKMNP-Z2-9]{4}-[A-HJKMNP-Z2-9]{4}$")

    def test_parse_link_command(self):
        self.assertEqual(parse_link_command("!link k7qm-3xwd"), "K7QM-3XWD")
        self.assertEqual(parse_link_command("  !link   K7QM-3XWD  "), "K7QM-3XWD")
        self.assertIsNone(parse_link_command("!link"))
        self.assertIsNone(parse_link_command("hello !link K7QM-3XWD"))
        self.assertIsNone(parse_link_command("!link K7QM-3XWD and more"))
        self.assertIsNone(parse_link_command(None))


class AuthInputTests(unittest.TestCase):
    def test_full_url(self):
        code, state = parse_auth_input("https://localhost/callback?code=abc123&state=xyz")
        self.assertEqual((code, state), ("abc123", "xyz"))

    def test_url_in_angle_brackets(self):
        self.assertEqual(parse_auth_input("<https://localhost/callback?code=abc&state=s>"), ("abc", "s"))

    def test_bare_code(self):
        self.assertEqual(parse_auth_input("abc123"), ("abc123", None))

    def test_query_fragment_only(self):
        self.assertEqual(parse_auth_input("code=abc&state=s"), ("abc", "s"))

    def test_empty(self):
        self.assertEqual(parse_auth_input("   "), (None, None))


class ExtractTests(unittest.TestCase):
    def test_tier_variants(self):
        self.assertEqual(extract_tier({"tier": "Gold"}), "gold")
        self.assertEqual(extract_tier({"tier_name": "Gold", "tier": 2}), "gold")
        self.assertEqual(extract_tier({"tier": {"name": "Gold", "id": 7}}), "gold")
        self.assertEqual(extract_tier({"tier": {"id": 7}}), "7")
        self.assertEqual(extract_tier({"subscription": {"tier": "Silver"}}), "silver")
        self.assertEqual(extract_tier("Gold"), "gold")
        self.assertEqual(extract_tier(2), "2")

    def test_tier_unknown(self):
        self.assertIsNone(extract_tier(None))
        self.assertIsNone(extract_tier(True))
        self.assertIsNone(extract_tier({"username": "bob"}))
        self.assertIsNone(extract_tier({"tier": None}))

    def test_tier_first_source_wins(self):
        self.assertEqual(extract_tier(None, {"tier": "b"}, {"tier": "c"}), "b")

    def test_username_variants(self):
        self.assertEqual(extract_username({"username": "Bob"}), "bob")
        self.assertEqual(extract_username({"subscriber": {"username": "Bob"}}), "bob")
        self.assertEqual(extract_username({"user": "@Bob"}), "bob")
        self.assertIsNone(extract_username({"foo": "bar"}))
        self.assertIsNone(extract_username(None))
        self.assertIsNone(extract_username({"username": ""}))


class PlanRolesTests(unittest.TestCase):
    TIERS = {"gold": 10, "silver": 20}

    def plan(self, **kw):
        base = dict(is_subscriber=True, tier=None, tier_roles=self.TIERS, default_role=None, current_role_ids=[])
        base.update(kw)
        return plan_roles(**base)

    def test_new_gold_subscriber(self):
        p = self.plan(tier="gold")
        self.assertEqual((p.add, p.remove, p.target), (frozenset({10}), frozenset(), 10))

    def test_upgrade_swaps_roles(self):
        p = self.plan(tier="gold", current_role_ids=[20, 999])
        self.assertEqual(p.add, frozenset({10}))
        self.assertEqual(p.remove, frozenset({20}))  # 999 is not ours, never touched

    def test_already_correct_is_noop(self):
        p = self.plan(tier="gold", current_role_ids=[10, 999])
        self.assertEqual((p.add, p.remove), (frozenset(), frozenset()))

    def test_expired_removes_all_managed(self):
        p = self.plan(is_subscriber=False, current_role_ids=[10, 20, 999], default_role=30)
        self.assertEqual(p.remove, frozenset({10, 20}))
        self.assertEqual(p.add, frozenset())

    def test_expired_also_removes_default(self):
        p = self.plan(is_subscriber=False, current_role_ids=[30], default_role=30)
        self.assertEqual(p.remove, frozenset({30}))

    def test_unknown_tier_uses_default(self):
        p = self.plan(tier=None, default_role=30)
        self.assertEqual(p.add, frozenset({30}))
        p = self.plan(tier="platinum", default_role=30)
        self.assertEqual(p.add, frozenset({30}))

    def test_default_replaced_when_tier_becomes_known(self):
        p = self.plan(tier="silver", default_role=30, current_role_ids=[30])
        self.assertEqual((p.add, p.remove), (frozenset({20}), frozenset({30})))

    def test_unplaceable_subscriber_is_left_alone(self):
        # Unmapped tier, no default: never strip a role we can't justify removing.
        p = self.plan(tier="platinum", default_role=None, current_role_ids=[10])
        self.assertEqual((p.add, p.remove, p.target), (frozenset(), frozenset(), None))

    def test_no_mappings_at_all(self):
        p = self.plan(tier="gold", tier_roles={}, default_role=None, current_role_ids=[1, 2])
        self.assertEqual((p.add, p.remove), (frozenset(), frozenset()))


class MergeTests(unittest.TestCase):
    def test_merge(self):
        known = {"a": {"tier": "gold", "ts": 1}, "b": {"tier": "silver", "ts": 2}}
        new, added, expired = merge_subscribers(known, ["A", "c"], now=99)
        self.assertEqual(new, {"a": {"tier": "gold", "ts": 1}, "c": {"tier": None, "ts": 99}})
        self.assertEqual(added, {"c"})
        self.assertEqual(expired, {"b"})

    def test_empty_current_expires_everyone(self):
        new, added, expired = merge_subscribers({"a": {"tier": None, "ts": 1}}, [], now=5)
        self.assertEqual((new, added, expired), ({}, set(), {"a"}))


if __name__ == "__main__":
    unittest.main()
