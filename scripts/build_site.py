"""Build only reviewed public content; never open a local database or raw archive."""
from argparse import ArgumentParser
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path: sys.path.insert(0, str(ROOT))
from pulse.layers import LAYER_IDS, annotate as annotate_layers, tracking as layer_tracking
from pulse import wall, wall_review
from scripts.public_rotation import MAX_ARTICLES, MAX_SOURCES, rotate_snapshot
FORMAT = 'ai-stock-pulse-static-v1'
OUTPUTS = {'index.html', 'app.js', 'styles.css', 'finance.js', 'finance.css', 'visit-state.js', 'wall.js', 'wall.css', 'favicon.svg', 'data/dashboard.json', 'build.json', '.nojekyll'}
TOP_FIELDS = {'reviewed_at', 'headline', 'bullets', 'notice', 'articles', 'sources', 'ledger', 'earnings'}
ARTICLE_FIELDS = {'id','title','url','published_at','date_kind','date_precision','source_id','source_name','source_role','lens','relevance','observation','summary','implication','beneficiaries','risks','counterevidence','confirms','refutes','uncertainty','entities','rank','event_date','event_start','event_end','reviewed_at','report_period','publication_note','claim_type','access_note','source_date_note','methodology_url','republished_at','quote_as_of','highlights','ai_layers','reading_review'}
READING_REVIEW_FIELDS = {'key_takeaway','worth_reading','rationale','basis','reviewed_at','content_hash'}
READING_REVIEW_BASIS = 'GPT triage of the existing reviewed research snapshot; original sources were not newly verified.'
HIGHLIGHT_FIELDS = {'title','observation','claim_type','implication','source_url','source_date'}
RECORD_FIELDS = {'ledger':{'id','as_of','source_url','source_date','from_entity','to_entity','instrument','status','amount','currency','note','overlap_group','risk','payment_status','revenue_status','reviewed_at','flow_type','flow_label','uncertainty','sources','changed_at'},'earnings':{'id','as_of','source_url','source_date','company','period','metric','unit','reported','reported_period','guidance','guidance_period','consensus','consensus_source_url','consensus_as_of','consensus_period','note'}}
SOURCE_FIELDS = {'id','name','url','role','kind','reviewed_at','quality_note','topics','access_note','source_date','publication_note'}
DOMAINS = [
    ('funding', 'Funding & valuation', 'Usable financing can fund construction before customer cash arrives; conditional commitments do not yet provide that cash.'),
    ('demand', 'Paid demand', 'Recurring paid usage and collections support durable demand; contracts and temporary credits alone do not.'),
    ('capacity', 'Capacity delivery', 'Power and commissioning delays can postpone revenue despite demand; planned capacity is not operating supply.'),
    ('earnings', 'Earnings', 'Reported growth matters more when margins and cash keep pace; guidance remains a forecast, not an earned result.'),
    ('models', 'Model economics', 'Lower cost per successful task can improve adoption and margins if reliability holds; token price alone is incomplete.'),
    ('policy', 'Policy & constraints', 'Binding rules can restrict sales or delay capacity; proposals and exemptions may leave the actual impact unresolved.'),
]


def iso(value):
    if not isinstance(value, str): raise ValueError('A reviewed/publication date must be an ISO string')
    try: parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError: raise ValueError('Invalid ISO date')
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def safe_text(value):
    if isinstance(value, dict):
        for item in value.values(): safe_text(item)
    elif isinstance(value, list):
        for item in value: safe_text(item)
    elif isinstance(value, str):
        if re.search(r'/Users/|/home/|[A-Z]:\\Users\\|-----BEGIN .*PRIVATE KEY-----|\b(?:gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{25,}|AKIA[A-Z0-9]{16})\b', value):
            raise ValueError('Private path or credential-like content is forbidden in a public artifact')
        if len(value) > 2500: raise ValueError('Public fields must be short summaries, not article bodies')


def public_url(value):
    parsed = urlsplit(value)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.hostname in ('localhost','127.0.0.1','::1') or parsed.hostname.endswith('.local'):
        raise ValueError('Public evidence requires a plain HTTPS URL')


def reading_content_hash(item):
    """Bind triage to research content, excluding rank and review-time noise."""
    fields = ('title','url','published_at','source_id','observation','summary',
              'implication','uncertainty','highlights','risks','counterevidence',
              'confirms','refutes','beneficiaries','report_period','claim_type',
              'access_note','publication_note','source_date_note','event_date',
              'event_start','event_end','quote_as_of')
    content = {key: item.get(key) for key in fields}
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def validate_reading_review(value, source_reviewed_at, item):
    """Reading priority is dated separately from the original evidence review."""
    if not isinstance(value, dict) or set(value) != READING_REVIEW_FIELDS:
        raise ValueError('Reading review requires exactly the public triage fields')
    for field, limit in (('key_takeaway',350),('rationale',500)):
        if not isinstance(value[field], str) or not value[field].strip() or len(value[field]) > limit:
            raise ValueError('Reading review requires concise takeaway and rationale')
    if value['worth_reading'] not in ('dig_deeper','skim','skip','unavailable'):
        raise ValueError('Reading review judgment must use an explicit reading priority')
    if value['basis'] != READING_REVIEW_BASIS:
        raise ValueError('Reading review must disclose its existing-snapshot basis')
    if not wall.valid_hash(value['content_hash']) or value['content_hash'] != reading_content_hash(item):
        raise ValueError('Reading review does not match the current research content; review the changed article again')
    stamp = value['reviewed_at']
    if not isinstance(stamp, str):
        raise ValueError('Reading review requires a dated timestamp')
    try:
        parsed = datetime.fromisoformat(stamp.replace('Z','+00:00'))
    except ValueError:
        raise ValueError('Reading review requires a dated timestamp')
    if parsed.tzinfo is None or parsed > datetime.now(timezone.utc) or parsed < iso(source_reviewed_at):
        raise ValueError('Reading review timestamp must follow the source review and cannot be future or undated')


def validate_brief_shape(raw):
    if not isinstance(raw, dict) or not TOP_FIELDS <= raw.keys() or raw.keys() - TOP_FIELDS - {'decision_brief'}:
        raise ValueError('Public brief must use the explicit reviewed schema')


def validate_decision_brief(raw):
    if 'decision_brief' not in raw:
        return
    brief = raw['decision_brief']
    if not isinstance(brief, dict) or set(brief) != {'reviewed_at', 'status', 'picks'}:
        raise ValueError('Decision brief requires reviewed_at, status and picks')
    if brief['reviewed_at'] != raw['reviewed_at']:
        raise ValueError('Decision brief must match the current editorial review timestamp')
    picks = brief['picks']
    if not isinstance(picks, list) or brief['status'] not in ('quiet', 'selected'):
        raise ValueError('Decision brief needs an explicit editorial status')
    if (brief['status'] == 'quiet' and picks) or (brief['status'] == 'selected' and not 1 <= len(picks) <= 3):
        raise ValueError('Select one to three material changes, or use reviewed quiet with no picks')
    retained = {row['id']: row for row in raw['articles']}
    seen = set()
    prose = {'what_changed', 'why_it_matters', 'watch_next'}
    for pick in picks:
        if not isinstance(pick, dict) or set(pick) != prose | {'article_id', 'evidence_hash'}:
            raise ValueError('Decision pick must identify the reviewed source article and three concise lines')
        if any(not isinstance(pick[key], str) or not pick[key].strip() or len(pick[key]) > 200
               or any(ord(c) < 32 or c in '<>' for c in pick[key]) for key in prose):
            raise ValueError('Decision lines must be plain text, nonempty and at most 200 characters')
        ident = pick['article_id']
        if not isinstance(ident, str) or ident not in retained or ident in seen:
            raise ValueError('Decision pick must reference a unique article retained in this edition')
        seen.add(ident)
        article = retained[ident]
        if article.get('relevance') != 'material' or not article.get('confirms') or not article.get('refutes'):
            raise ValueError('Decision pick requires a reviewed material change and supporting and disconfirming tests')
        review = article.get('reading_review') or {}
        digest = pick['evidence_hash']
        if not wall.valid_hash(digest) or digest != review.get('content_hash') or digest != reading_content_hash(article):
            raise ValueError('Decision brief text must bind to the current source-reviewed article')


def validate_content(raw, *, check_decision=True):
    """Validate all candidate evidence before public-view rotation can remove rows."""
    validate_brief_shape(raw)
    safe_text(raw)
    reviewed = iso(raw['reviewed_at'])
    if reviewed > datetime.now(timezone.utc): raise ValueError('Review date cannot be in the future')
    if not len(raw['articles']) or not len(raw['sources']): raise ValueError('Public snapshot must be populated')
    ids = set()
    for source in raw['sources']:
        if set(source) - SOURCE_FIELDS: raise ValueError('Unexpected public source field')
        for key in ('id','name','url','role','reviewed_at','quality_note','topics'):
            if key not in source: raise ValueError('Missing public source field: '+key)
        if source['id'] in ids or source['role'] not in ('primary','secondary'): raise ValueError('Sources must have unique IDs and reviewed evidence roles')
        if source.get('source_date') and iso(source['source_date']) > reviewed: raise ValueError('Source date cannot be later than snapshot review')
        if iso(source['reviewed_at']) > reviewed: raise ValueError('Source review is later than the snapshot')
        public_url(source['url']);ids.add(source['id'])
    article_ids = set()
    for item in raw['articles']:
        if set(item) - ARTICLE_FIELDS: raise ValueError('Unexpected public article field')
        for key in ('id','title','url','published_at','date_kind','source_id','source_role','lens','observation','summary','implication','counterevidence','confirms','refutes','uncertainty','entities','rank'):
            if key not in item: raise ValueError('Missing reviewed article field: '+key)
        if item['id'] in article_ids or item['source_id'] not in ids: raise ValueError('Duplicate article or unknown public source')
        if item['source_role'] not in ('primary','secondary') or iso(item['published_at']) > reviewed: raise ValueError('Unreviewed/future evidence cannot be published')
        public_url(item['url'])
        for date_key in ('reviewed_at','event_start','event_end'):
            if item.get(date_key) and iso(item[date_key]) > reviewed:
                raise ValueError('Article context dates cannot be later than review')
        if item.get('event_start') and item.get('event_end') and iso(item['event_start']) > iso(item['event_end']):
            raise ValueError('Event date range is reversed')
        if item.get('methodology_url'): public_url(item['methodology_url'])
        if 'reading_review' in item:
            validate_reading_review(item['reading_review'], item.get('reviewed_at') or raw['reviewed_at'], item)
        if 'ai_layers' in item:
            if not isinstance(item['ai_layers'], list) or any(key not in LAYER_IDS for key in item['ai_layers']) or len(set(item['ai_layers'])) != len(item['ai_layers']):
                raise ValueError('Public layer mappings must use unique framework IDs')
        if 'highlights' in item:
            if not isinstance(item['highlights'], list) or not 1 <= len(item['highlights']) <= 8:
                raise ValueError('Use one to eight short reviewed highlights')
            for highlight in item['highlights']:
                if not isinstance(highlight, dict) or set(highlight) != HIGHLIGHT_FIELDS or any(not isinstance(value, str) or not value.strip() for value in highlight.values()):
                    raise ValueError('Highlights require explicit claims, implications and dated sources')
                public_url(highlight['source_url'])
                if highlight['source_url'] not in {source['url'] for source in raw['sources']} or iso(highlight['source_date']) > reviewed:
                    raise ValueError('Highlight source must be reviewed and not future dated')
        article_ids.add(item['id'])
    if check_decision:
        validate_decision_brief(raw)
    # Validation functions inspect input only and do not create a database.
    import sys
    if str(ROOT) not in sys.path: sys.path.insert(0, str(ROOT))
    from pulse.research import validate
    for section in ('ledger','earnings'):
        for record in raw[section]:
            if set(record)-RECORD_FIELDS[section]: raise ValueError('Unexpected public financial-record field')
            if record.get('reviewed_at') and iso(record['reviewed_at']) > reviewed: raise ValueError('Record review cannot be later than snapshot')
            for field in ('source_date','as_of','changed_at'):
                if record.get(field) and iso(record[field]) > reviewed: raise ValueError('Financial context date cannot be later than review')
            reviewed_urls={source['url'] for source in raw['sources']}
            if record.get('source_url') not in reviewed_urls: raise ValueError('Financial record source must be in the reviewed references')
            for extra in record.get('sources',[]):
                if not isinstance(extra,dict) or set(extra)-{'url','title','date','role'}: raise ValueError('Unexpected supplemental source field')
                if extra.get('date') and iso(extra['date']) > reviewed: raise ValueError('Supplemental source date cannot be later than review')
                if extra.get('url') not in reviewed_urls: raise ValueError('Supplemental source must be reviewed')
            validate(section, deepcopy(record))
    return raw


def validate_public(raw):
    # This public boundary keeps the existing finite limits. Oversized catalogs
    # are accepted only by the separate preparation path, never by this validator.
    validate_brief_shape(raw)
    if not 1 <= len(raw['articles']) <= MAX_ARTICLES or not 1 <= len(raw['sources']) <= MAX_SOURCES:
        raise ValueError('Public snapshot must be small and populated')
    return validate_content(raw)


def prepare_snapshot(raw):
    validate_content(raw, check_decision=False)
    missing = sum('reading_review' not in item for item in raw['articles'])
    if missing:
        raise ValueError('Curated research publication blocked: '+str(missing)+' article(s) lack a structured reading review. Add a key takeaway and worth-reading assessment before building.')
    validate_decision_brief(raw)
    selected, report = rotate_snapshot(raw)
    validate_public(selected)
    return selected, report


def dashboard(raw, accounts, commit):
    stamp=raw['reviewed_at']
    articles=[]
    for value in sorted(raw['articles'], key=lambda x: x['rank']):
        item=deepcopy(value)
        item.update(visitKind='curated', editorial_rank=item.pop('rank'), first_seen_at=stamp, observed_at=stamp,
                    review_status='unreviewed', verification_status='source_reviewed_not_independently_audited',
                    inference_type='conditional_editorial_inference', article_ids=[item['id']], related_count=0,
                    score_reason='Editorial order in this selected, manually reviewed public snapshot. It is not a price forecast or a confidence score.')
        articles.append(annotate_layers(item))
    sources=[{**source,'status':'reviewed','item_count':sum(a['source_id']==source['id'] for a in articles)} for source in raw['sources']]
    domains=[]
    for key,name,takeaway in DOMAINS:
        mapped=[s['id'] for s in sources if key in s.get('topics',[])]
        domains.append({'id':key,'name':name,'takeaway':takeaway,'status':'snapshot' if mapped else 'gap','connected_sources':mapped,
                        'note':'Reviewed sources are included for this topic; no live ingestion or complete coverage is implied.' if mapped else 'No reviewed item for this topic in the current public snapshot.'})
    safe_text(accounts)
    return {'as_of':stamp,'publication':{'mode':'static','reviewed_at':stamp,'notice':raw['notice'],'repository_url':'https://github.com/johnson-lee-v0/ai-news','commit':commit,'draft':commit=='uncommitted'},
            'decision_brief':deepcopy(raw.get('decision_brief')),
            'articles':articles,'stories':deepcopy(articles),'sources':sources,'refreshes':[], 'leads':[], 'notes':[], 'reviews':{},
            'ledger':raw['ledger'],'earnings':raw['earnings'],'accounts':accounts,'layer_tracking':layer_tracking(articles,sources,static=True),
            'x_access':{'status':'not_connected','automatic':False,'can_capture':False,'detail':'This public snapshot does not collect X posts, trends or engagement. Profile links are a reading list; saved leads remain a local-app feature.'},
            'coverage':{'domains':domains,'gaps':['This is a selected reviewed snapshot, not a live or exhaustive feed.','X trends, live market/CDS quotes and consensus are not connected.','Only verified material updates pass the separate publication review; raw local refreshes are never published directly.'],'note':'Included sources were reviewed for this publication. These are not live endpoint-health checks.'},
            'watchlist':{'entities':sorted({e for a in articles for e in a['entities']}),'topics':[x[0] for x in DOMAINS]},
            'brief':{'headline':raw['headline'],'bullets':raw['bullets'],'coverage_note':raw['notice'],'priority_items':deepcopy(articles),'priority_takeaways':[]},
            'stats':{'articles':len(articles),'total_articles':len(articles),'story_count':len(articles),'new_items':0,'changed_items':0,'source_ok':0,'source_total':len(sources),'needs_review':0,'recent_items':0,'discovery_items':0,'last_refresh':None}}


def revision():
    value=os.environ.get('GITHUB_SHA')
    if not value:
        try:
            dirty=subprocess.check_output(['git','status','--porcelain','--untracked-files=normal'],cwd=ROOT,text=True,stderr=subprocess.DEVNULL).strip()
            value='uncommitted' if dirty else subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True,stderr=subprocess.DEVNULL).strip()
        except (OSError,subprocess.CalledProcessError): value='uncommitted'
    if value!='uncommitted' and not re.fullmatch(r'[0-9a-f]{40}',value): raise ValueError('Invalid public commit identifier')
    return value


def build(output, source=None):
    output=Path(output)
    source=Path(source) if source else ROOT/'public/brief.json'
    raw,rotation=prepare_snapshot(json.loads(source.read_text(encoding='utf-8')))
    # Apply the same bounded projection that the reviewer queues. A raw refresh
    # may retain unreviewed local records, but none may enter this public build.
    wall_path=ROOT/'public/wall.json'
    personal_wall,_,_=wall_review.publication_wall(json.loads(wall_path.read_text(encoding='utf-8')))
    if output.exists():
        existing={str(p.relative_to(output)) for p in output.rglob('*') if p.is_file()}
        if existing-OUTPUTS or any(p.is_symlink() for p in output.rglob('*')): raise ValueError('Build output contains unexpected files; refusing to publish or remove them')
        if existing and (not (output/'build.json').exists() or json.loads((output/'build.json').read_text()).get('format')!=FORMAT): raise ValueError('Build output is not an owned static artifact')
    output.mkdir(parents=True,exist_ok=True)
    (output/'data').mkdir(exist_ok=True)
    account_data=json.loads((ROOT/'config/accounts.json').read_text())
    accounts=account_data['accounts'] if isinstance(account_data,dict) else account_data
    commit=revision()
    payload=dashboard(raw,accounts,commit)
    # The independently maintained wall survives market-only editorial updates.
    payload['personal_wall']=personal_wall
    safe_text(payload['personal_wall'])
    (output/'data/dashboard.json').write_text(json.dumps(payload,indent=2,ensure_ascii=False,sort_keys=True)+'\n')
    html=(ROOT/'static/index.html').read_text().replace('<html lang="en">','<html lang="en" data-mode="static">')
    html=html.replace('href="/styles.css"','href="./styles.css"').replace('src="/app.js"','src="./app.js"')
    html=html.replace('</head>', '<link rel="icon" type="image/svg+xml" href="./favicon.svg">\n<meta http-equiv="Content-Security-Policy" content="'+wall.content_security_policy(static=True)+'">\n</head>')
    if 'data-mode="static"' not in html: raise ValueError('Static HTML marker missing')
    (output/'index.html').write_text(html)
    for name in ('app.js','styles.css','finance.js','finance.css','visit-state.js','wall.js','wall.css'): (output/name).write_bytes((ROOT/'static'/name).read_bytes())
    (output/'favicon.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="7" fill="#f5f4ee"/><path stroke="#226d60" stroke-width="4" stroke-linecap="round" d="M8 20V13M16 24V8M24 27V5"/></svg>\n')
    (output/'.nojekyll').write_text('')
    files={str(p.relative_to(output)):hashlib.sha256(p.read_bytes()).hexdigest() for p in output.rglob('*') if p.is_file() and p.name!='build.json'}
    manifest={'format':FORMAT,'commit':commit,'reviewed_at':raw['reviewed_at'],'files':files,
              'rotation':{'policy':rotation['policy'],'input_counts':rotation['input_counts'],
                          'retained_counts':rotation['retained_counts']}}
    (output/'build.json').write_text(json.dumps(manifest,indent=2,sort_keys=True)+'\n')
    return manifest


if __name__=='__main__':
    parser=ArgumentParser(description=__doc__);parser.add_argument('--output',type=Path,default=ROOT/'_site')
    args=parser.parse_args(); result=build(args.output)
    print(json.dumps({'artifact_files':len(result['files'])+1,'reviewed_at':result['reviewed_at'],'commit':result['commit']}))
