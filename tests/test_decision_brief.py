from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from scripts.build_site import ROOT, dashboard, prepare_snapshot, reading_content_hash, validate_public
from scripts.write_decision_brief import make_brief, write


class DecisionBriefTests(unittest.TestCase):
    def setUp(self):
        self.raw = json.loads((ROOT/'public/brief.json').read_text(encoding='utf-8'))
        self.raw.pop('decision_brief', None)
        self.cards = [row for row in self.raw['articles'] if row.get('relevance') == 'material']
        self.first, self.second = self.cards[-1], self.cards[0]

    def selection(self, *articles):
        return {'reviewed_at': self.raw['reviewed_at'], 'status': 'selected', 'picks': [
            {'article_id': row['id'], 'what_changed': 'A synthetic price was confirmed.',
             'why_it_matters': 'The reviewed case depends on delivery.',
             'watch_next': 'Wait for a documented delivery.'} for row in articles]}

    def test_not_curated_is_distinct_from_reviewed_quiet(self):
        self.assertIsNone(dashboard(self.raw, [], 'a'*40)['decision_brief'])
        quiet = {'reviewed_at': self.raw['reviewed_at'], 'status': 'quiet', 'picks': []}
        result = make_brief(self.raw, quiet)
        self.assertEqual(dashboard(result, [], 'a'*40)['decision_brief'], quiet)

    def test_rank_and_evidence_hash_preserved_without_mutating_original_edition(self):
        result = make_brief(self.raw, self.selection(self.first, self.second))
        visible, _ = prepare_snapshot(result)
        brief = dashboard(visible, [], 'a'*40)['decision_brief']
        self.assertEqual([pick['article_id'] for pick in brief['picks']], [self.first['id'], self.second['id']])
        self.assertEqual(brief['picks'][0]['evidence_hash'], reading_content_hash(self.first))
        self.assertNotIn('decision_brief', self.raw)
        self.assertEqual(result['articles'], self.raw['articles'])

    def test_reject_invalid_shape_invalid_hash_timing_and_removed_articles(self):
        for edit in [
            lambda b: b.update(reviewed_at='2000-01-01T00:00:00Z'),
            lambda b: b.update(status='quiet'),
            lambda b: b.update(status='selected', picks=[]),
            lambda b: b['picks'].append(b['picks'][0]),
            lambda b: b['picks'][0].update(what_changed='A'*201),
            lambda b: b['picks'][0].update(what_changed='Untrusted <b>markup</b>'),
            lambda b: b['picks'][0].update(article_id='not-retained'),
        ]:
            with self.subTest(edit=edit):
                draft = self.selection(self.first)
                edit(draft)
                with self.assertRaises(ValueError):
                    make_brief(self.raw, draft)
        result = make_brief(self.raw, self.selection(self.first))
        invalid = deepcopy(result); invalid['decision_brief']['picks'][0]['evidence_hash'] = 'e'*64
        with self.assertRaisesRegex(ValueError, 'current source-reviewed article'):
            validate_public(invalid)
        invalid = deepcopy(result); invalid['articles'] = [row for row in invalid['articles'] if row['id'] != self.first['id']]
        with self.assertRaisesRegex(ValueError, 'retained'):
            validate_public(invalid)

    def test_reject_nonmaterial_story(self):
        draft = deepcopy(self.raw)
        row = next(row for row in draft['articles'] if row['id'] == self.first['id'])
        row['relevance'] = 'watch'
        row['reading_review']['content_hash'] = reading_content_hash(row)
        with self.assertRaisesRegex(ValueError, 'material change'):
            make_brief(draft, self.selection(self.first))

    def test_writer_keeps_input_bytes_on_validation_failure_and_writes_deterministically(self):
        with tempfile.TemporaryDirectory() as directory:
            base, choices = Path(directory)/'brief.json', Path(directory)/'choices.json'
            base.write_text(json.dumps(self.raw), encoding='utf-8')
            choices.write_text(json.dumps(self.selection(self.first)), encoding='utf-8')
            write(base, choices, base)
            first = base.read_bytes()
            write(base, choices, base)
            self.assertEqual(base.read_bytes(), first)
            choices.write_text('{"bad":"input"}', encoding='utf-8')
            with self.assertRaises(ValueError):
                write(base, choices, base)
            self.assertEqual(base.read_bytes(), first)
