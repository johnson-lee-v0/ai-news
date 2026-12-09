"""Attach a source-bound, short editorial brief to an already retained public edition."""
from argparse import ArgumentParser
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.build_site import reading_content_hash, validate_public


def make_brief(edition, editorial):
    validate_public(edition)
    if not isinstance(editorial, dict) or set(editorial) != {'reviewed_at', 'status', 'picks'}:
        raise ValueError('Editorial file requires reviewed_at, status and picks')
    if editorial['reviewed_at'] != edition['reviewed_at'] or not isinstance(editorial['picks'], list):
        raise ValueError('Editorial file must refer to the exact reviewed edition')
    retained = {row['id']: row for row in edition['articles']}
    picks = []
    for pick in editorial['picks']:
        if not isinstance(pick, dict) or set(pick) != {'article_id', 'what_changed', 'why_it_matters', 'watch_next'}:
            raise ValueError('An editorial pick requires a retained article ID and three short lines')
        ident = pick['article_id']
        if not isinstance(ident, str) or ident not in retained:
            raise ValueError('Choose decision picks after rotation; article was not retained')
        picks.append({**pick, 'evidence_hash': reading_content_hash(retained[ident])})
    result = {**edition, 'decision_brief': {**editorial, 'picks': picks}}
    return validate_public(result)


def write(brief_file, editorial_file, output):
    brief_file, editorial_file, output = map(Path, (brief_file, editorial_file, output))
    if output.is_symlink() or output.resolve() == editorial_file.resolve():
        raise ValueError('Decision output must be a reviewed public brief, not the editorial input or a symlink')
    raw = json.loads(brief_file.read_text(encoding='utf-8'))
    editorial = json.loads(editorial_file.read_text(encoding='utf-8'))
    value = make_brief(raw, editorial)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=output.parent, delete=False) as temp:
            temp_path = Path(temp.name)
            temp.write(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp_path, output)
    finally:
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()
    return {'reviewed_at': value['reviewed_at'], 'status': value['decision_brief']['status'],
            'article_ids': [pick['article_id'] for pick in value['decision_brief']['picks']]}


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--brief', required=True, type=Path, help='Validated public output of prepare_public.py')
    parser.add_argument('--editorial', required=True, type=Path, help='Explicit ranked editorial draft for this edition')
    parser.add_argument('--output', required=True, type=Path, help='Staged public brief path to create or replace')
    args = parser.parse_args()
    print(json.dumps(write(args.brief, args.editorial, args.output), ensure_ascii=False))
