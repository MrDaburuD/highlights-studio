import unittest

import helpers  # noqa: F401
import expand_selected_candidates as expand
import pick_tiktoks


def clip(cid, start, end, **extra):
    item = {"id": cid, "start": start, "end": end,
            "original_start": start, "original_end": end}
    item.update(extra)
    return item


class ExpandTests(unittest.TestCase):
    def test_overlapping_clips_are_merged(self):
        merged, ids = expand.merge_overlaps([
            clip("candidate_075", 3297.5, 3345.85),
            clip("candidate_076", 3331.0, 3382.06),
        ])

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["id"], "candidate_075_076")
        self.assertEqual((merged[0]["start"], merged[0]["end"]), (3297.5, 3382.06))
        self.assertEqual(ids, ["candidate_075_076"])

    def test_non_overlapping_untouched(self):
        merged, ids = expand.merge_overlaps([clip("a", 0, 10), clip("b", 20, 30)])
        self.assertEqual((len(merged), ids), (2, []))

    def test_chain_of_three_merges_into_one(self):
        merged, _ = expand.merge_overlaps(
            [clip("a", 0, 10), clip("b", 8, 20), clip("c", 18, 30)])
        self.assertEqual((len(merged), merged[0]["end"]), (1, 30))

    def test_touching_clips_stay_separate(self):
        merged, _ = expand.merge_overlaps([clip("a", 0, 10), clip("b", 10, 20)])
        self.assertEqual(len(merged), 2)

    def test_duration_updated(self):
        merged, _ = expand.merge_overlaps([clip("a", 0, 10), clip("b", 5, 25)])
        self.assertEqual(merged[0]["duration"], 25)

    def test_unsorted_input(self):
        merged, _ = expand.merge_overlaps([clip("b", 20, 30), clip("a", 0, 10)])
        self.assertEqual([m["id"] for m in merged], ["a", "b"])


class PickTiktokTests(unittest.TestCase):
    def test_short_clip_untouched(self):
        item = {"start": 10, "end": 40}
        result, trimmed = pick_tiktoks.trim_to_max(item, 60)
        self.assertEqual((result, trimmed), (item, False))

    def test_long_clip_trimmed_around_core(self):
        item = {"start": 0, "end": 120, "core_start_audio": 80, "core_end_audio": 90}
        result, trimmed = pick_tiktoks.trim_to_max(item, 60)

        self.assertTrue(trimmed)
        self.assertEqual(result["end"] - result["start"], 60)
        self.assertLessEqual(result["start"], 80)
        self.assertGreaterEqual(result["end"], 90)

    def test_trim_stays_inside_original(self):
        item = {"start": 100, "end": 190, "core_start_audio": 101, "core_end_audio": 102}
        result, _ = pick_tiktoks.trim_to_max(item, 60)
        self.assertGreaterEqual(result["start"], 100)
        self.assertLessEqual(result["end"], 190)

    def test_best_clips_chosen_in_chronological_order(self):
        items = [
            {"id": f"c{i}", "start": i * 100, "end": i * 100 + 30, "score": s}
            for i, s in enumerate([10, 90, 50, 70, 30])
        ]
        chosen = pick_tiktoks.pick(items, 3, 2, 5, 60, 8)
        self.assertEqual([c["id"] for c in chosen], ["c1", "c2", "c3"])

    def test_count_is_clamped(self):
        items = [{"id": f"c{i}", "start": i * 100, "end": i * 100 + 30, "score": i}
                 for i in range(10)]
        self.assertEqual(len(pick_tiktoks.pick(items, 99, 5, 8, 60, 8)), 8)
        self.assertEqual(len(pick_tiktoks.pick(items, 1, 5, 8, 60, 8)), 5)

    def test_too_short_clips_dropped(self):
        items = [{"id": "x", "start": 0, "end": 3, "score": 99}]
        self.assertEqual(pick_tiktoks.pick(items, 5, 1, 5, 60, 8), [])

    def test_rank_prefers_selection_score(self):
        item = {"score": 10, "auto_selection": {"final_selection_score": 55.5}}
        self.assertEqual(pick_tiktoks.rank_of(item), 55.5)


if __name__ == "__main__":
    unittest.main()
