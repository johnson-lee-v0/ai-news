"""Synthetic regression cases for a capped public window over a retained archive."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pulse import wall, wall_review
from scripts import prepare_public
from test_wall_queue import add_item, mark_reviewed
from test_public_rotation import reviewed_fixture


class PublicationWindowTests(unittest.TestCase):
    def setUp(self):
        self.payload = wall.empty_payload()
        self.payload["updated_at"] = "2026-11-27T14:00:00Z"

    def item(self, key, published, *, seen=None, source="unusual-whales-blog", fmt="article"):
        item = add_item(self.payload, key, source, seen=seen, published=published)
        item["format"] = fmt
        mark_reviewed(item, unavailable=fmt == "video")
        return item

    def test_age_uses_publisher_then_discovery_not_review_or_observation(self):
        self.item("boundary-yes", "2026-11-14")
        self.item("boundary-no", "2026-11-13", seen=self.payload["updated_at"])
        self.item("same-utc-day", "2026-11-13T22:30:00-05:00")
        self.item("found-recently", None, seen="2026-11-25T00:00:00Z")
        self.item("found-long-ago", None, seen="2026-10-09T00:00:00Z")
        self.item("unknown", None)
        self.item("after-snapshot", "2026-11-28")
        before = deepcopy(self.payload)
        public, gate, receipt = wall_review.publication_wall(self.payload)
        self.assertEqual(self.payload, before)
        self.assertEqual(gate["reviewed_items"], 7)
        self.assertEqual(receipt["excluded"], {"undated": 1, "outside_window": 3})
        self.assertEqual(receipt["selected_by_discovery_date"], 1)
        self.assertEqual([r["id"] for r in public["items"]], ["same-utc-day", "boundary-yes", "found-recently"])
        self.assertIsNone(public["items"][-1]["published_at"])
        self.assertEqual(public["source_status"], self.payload["source_status"])
        self.assertEqual(public["updated_at"], self.payload["updated_at"])
        self.assertEqual(wall_review.publication_wall(public)[0], public)

    def test_long_form_window_not_an_unbounded_exception(self):
        self.item("recent-podcast", "2026-09-29", source="wall-street-skinny", fmt="podcast")
        self.item("old-podcast", "2026-09-28", source="wall-street-skinny", fmt="podcast")
        self.item("evergreen", "2026-10-10", source="tevis-investing", fmt="video")
        self.item("outdated-highlight", "2026-10-10", source="sixers-highlights", fmt="video")
        self.assertEqual([r["id"] for r in wall_review.publication_wall(self.payload)[0]["items"]],
                         ["evergreen", "recent-podcast"])

    def test_source_cap_for_all_types_is_stable_and_keeps_hashes(self):
        for i in reversed(range(20)):
            self.item("video-%02d" % i, "2026-11-25", source="tevis-investing", fmt="video")
        public, _, receipt = wall_review.publication_wall(self.payload)
        self.assertEqual(receipt["excluded"], {"over_source_cap": 4})
        self.assertEqual([r["id"] for r in public["items"]], ["video-%02d" % i for i in range(16)])
        for row in public["items"]:
            self.assertEqual(row["analysis"]["content_hash"], wall.item_content_hash(row))
        self.payload["items"].reverse()
        self.assertEqual(wall_review.publication_wall(self.payload)[0], public)

    def test_old_pending_blocks_before_archive_write_and_old_items_archived_after_review(self):
        expired = self.item("old-pending", "2022-01-01")
        expired["analysis"] = None
        new = self.item("new", "2026-11-26")
        with TemporaryDirectory() as td:
            root = Path(td)
            wall_file, brief = root / "local.json", root / "brief.json"
            archive, dest = root / "history", root / "public"
            dest.mkdir()
            previous = b"previous fixture\n"
            (dest / "wall.json").write_bytes(previous)
            brief.write_text(json.dumps(reviewed_fixture(2)))
            wall_file.write_text(json.dumps(self.payload))
            with self.assertRaisesRegex(ValueError, "1 displayed item.*lack"):
                prepare_public.prepare(brief, wall_file, archive, dest)
            self.assertEqual((dest / "wall.json").read_bytes(), previous)
            self.assertFalse(archive.exists())
            mark_reviewed(expired)
            exact = json.dumps(self.payload).encode()
            wall_file.write_bytes(exact)
            report = prepare_public.prepare(brief, wall_file, archive, dest)
            selected = json.loads((dest / "wall.json").read_text())
            self.assertEqual([row["id"] for row in selected["items"]], [new["id"]])
            self.assertEqual(report["wall_coverage"]["public_items"], 2)
            self.assertEqual(report["wall_rotation"]["selected"], 1)
            self.assertEqual(wall_file.read_bytes(), exact)
            self.assertIn(exact, [p.read_bytes() for p in archive.rglob("*.json")])

    def test_review_only_batches_drain_required_debt_not_optional_retries(self):
        for i in range(11):
            add_item(self.payload, "required-%02d" % i)
        mark_reviewed(add_item(self.payload, "optional", "f1-official"), unavailable=True)
        for remaining in (11, 7, 3, 0):
            q = wall_review.review_queue(self.payload, missing_only=True)
            self.assertEqual(q["required_work"]["minimum_batches"], (remaining + 3) // 4)
            self.assertEqual(q["required_work"]["missing_by_source"],
                             {"unusual-whales-blog": remaining} if remaining else {})
            self.assertEqual(len(q["items"]), min(4, remaining))
            self.assertNotIn("optional", [r["id"] for r in q["items"]])
            for r in q["items"]:
                mark_reviewed(next(i for i in self.payload["items"] if i["id"] == r["id"]))
        self.assertTrue(wall_review.coverage(self.payload)["complete"])
        self.assertEqual([r["id"] for r in wall_review.review_queue(self.payload)["items"]], ["optional"])
        with self.assertRaises(ValueError):
            wall_review.review_queue(self.payload, include_reviewed=True, missing_only=True)

    def test_unadmitted_young_rows_stay_deferred_not_silently_reviewed_or_deleted(self):
        for i in range(18):
            self.item("kept-%02d" % i, "2026-11-27")
        pending = self.item("younger-than-cutoff", "2026-11-25")
        pending["analysis"] = None
        before = deepcopy(self.payload)
        self.assertNotIn(pending["id"], [r["id"] for r in wall.public_projection(self.payload)["items"]])
        public, receipt, _ = wall_review.publication_wall(self.payload)
        self.assertEqual(self.payload, before)
        self.assertEqual(len(public["items"]), 16)
        self.assertNotIn(pending["id"], {i["id"] for i in public["items"]})
        self.assertTrue(receipt["complete"])
        self.assertEqual(receipt["deferred_in_window_by_source"], {"unusual-whales-blog": 1})
        self.assertEqual(receipt["reviewed_items"], 18)
        self.assertTrue(any("deferred" in msg for msg in public["coverage"]))
        # When a newer row in this same edition needs review, retirement of
        # the deferred item is not used to bypass that required obligation.
        self.payload["items"][0]["analysis"] = None
        with self.assertRaisesRegex(ValueError, "1 displayed item.*lack"):
            wall_review.publication_wall(self.payload)

    def test_discovery_date_does_not_overrun_known_publications(self):
        for i in range(17):
            self.item("found-%02d" % i, None, seen="2026-11-27T12:00:00Z")
        known = self.item("dated", "2026-11-26")
        published, _, receipt = wall_review.publication_wall(self.payload)
        self.assertEqual([i["id"] for i in published["items"]], [known["id"], "found-00", "found-01"])
        self.assertEqual(receipt["excluded"], {"over_discovery_cap": 15})
        self.assertEqual(receipt["selected_by_discovery_date"], 2)
        self.assertIsNone(published["items"][-1]["published_at"])

    def test_scheduled_hold_survives_another_refresh_then_resumes_after_reviews(self):
        from unittest.mock import Mock, patch
        from test_wall import feed
        for i in range(5):
            add_item(self.payload, "pending-%d" % i)
        with TemporaryDirectory() as td:
            store = Path(td) / "wall.json"
            store.write_text(json.dumps(self.payload))
            fetch = Mock(return_value=feed())
            # A second full refresh AND a targeted source check leave exact
            # bytes, dates and the pending population untouched between passes.
            for subset in (None, ["f1-official"]):
                before = store.read_bytes()
                result = wall.refresh_file(store, fetcher=fetch, source_ids=subset, hold_if_pending=True)
                self.assertEqual(result["state"], "review_pending")
                self.assertFalse(result["source_fetch_attempted"])
                self.assertEqual(store.read_bytes(), before)
            fetch.assert_not_called()
            raw = json.loads(store.read_text())
            for row in wall_review.review_queue(raw, missing_only=True)["items"]:
                mark_reviewed(next(i for i in raw["items"] if i["id"] == row["id"]))
            store.write_text(json.dumps(raw))
            before = store.read_bytes()
            self.assertEqual(wall.refresh_file(store, fetcher=fetch, hold_if_pending=True)["missing_reviews"], 1)
            self.assertEqual(store.read_bytes(), before)
            for i in raw["items"]:
                mark_reviewed(i)
            store.write_text(json.dumps(raw))
            with patch.object(wall, "SOURCES", [wall.SOURCES[0]]):
                result = wall.refresh_file(store, fetcher=fetch, now="2026-11-28T12:00:00Z", hold_if_pending=True)
            self.assertEqual(result["new_count"], 1)
            fetch.assert_called_once()
            self.assertEqual(len(wall_review.review_queue(wall.load_file(store), missing_only=True)["items"]), 1)

    def test_legacy_export_cannot_overwrite_paired_checkout_or_shared_input(self):
        from unittest.mock import patch
        from scripts import refresh_wall
        with self.assertRaisesRegex(ValueError, "paired public snapshots"):
            wall.write_public(refresh_wall.ROOT / "public/wall.json", self.payload)
        with TemporaryDirectory() as td:
            path = Path(td) / "public/wall.json"
            path.parent.mkdir()
            path.write_text(json.dumps(self.payload))
            before = path.read_bytes()
            with patch("sys.argv", ["refresh_wall", "--data-file", str(path),
                                    "--public-output", str(path), "--export-only"]):
                self.assertEqual(refresh_wall.main(), 1)
            self.assertEqual(path.read_bytes(), before)
            # Collector often lives outside of the separate Pages checkout.
            (Path(td) / ".git").touch()
            with self.assertRaisesRegex(ValueError, "paired public snapshots"):
                wall.write_public(path, self.payload)
            self.assertEqual(path.read_bytes(), before)
