"""Translate ordinary operator review controls into the existing strict type review.

No preference is inferred. Criticism, selection and inspected samples are supplied
by the declared operator; generated fields describe the authored design intent.
"""
from typography_intelligence.director import Review

def reviewed_selection(prepared, payload):
    packet=prepared['exploration'];alternatives=prepared['alternatives'];by_id={a['alternative_id']:a for a in alternatives}
    images=[r for r in prepared['images'] if r['kind']=='typography_diagnostic']
    if set(payload['inspected_samples'])!={r['id'] for r in images}:raise ValueError('Review exact entry, hold and exit samples for all typography ideas and omission')
    critiques=payload['concept_criticism'];concepts=[]
    for entry in packet['entries']:
        aid=entry['alternative_id'];a=by_id[aid]
        if a['design'] is None:continue
        criticism=critiques.get(aid,'').strip()
        if len(criticism)<30:raise ValueError('Describe visible strengths/weaknesses of every text idea')
        d=a['design'];basis=a.get('decision_basis') or {}
        concepts.append({'alternative_id':aid,'candidate_sha256':packet['candidates'][aid],'inspected_frame_indices':[s['index'] for s in entry['samples']],
            'creative_idea':a['reasoning'],'viewer_feeling':criticism[:500],'dominant':'environment','visual_character':criticism[:800],
            'image_relationship':a['grounding'],'line_breaks':basis.get('why_hierarchy','Operator-authored line layout, judged in exact rendered samples'),
            'color_relationship':basis.get('why_style','Authored ink/background relationship judged on the rendered picture'),
            'graphic_language':basis.get('why_motion','Authored title motion and geometry, exact rendered entry and exit reviewed'),
            'polish':criticism[:800],'context_specificity':a['grounding'],'tradeoff':criticism[:1000]})
    windows=[]
    for row in payload['preferences']:
        start,end=row['start_us'],row['end_us'];ids=[a['alternative_id'] for a in alternatives if a['start_us']==start and a['end_us']==end]
        if set(row['preference'])!=set(ids) or len(row['preference'])!=len(ids):raise ValueError('Rank every idea and the no-text alternative exactly once')
        reasons=row['assessment'].strip()
        if len(reasons)<30:raise ValueError('Explain actual rendered preference and whether omission is better')
        text=[i for i in ids if by_id[i]['design'] is not None]
        windows.append({'start_us':start,'end_us':end,'preference':row['preference'],
            'comparisons':[{'first':text[0],'second':i,'kind':'different_idea','distinction':critiques[text[0]]+' Compared with: '+critiques[i]} for i in text[1:]],
            'why_this_order':reasons,'why_not_simpler':reasons,'why_not_no_text':reasons})
    return Review.model_validate({'job_id':prepared['job']['job_id'],'provider':payload['actor']['kind'],'model':payload['actor']['name'],
        'observations':payload['assessment'],'inspected_frame_indices':sorted({r['frame_index'] for r in images}),
        'semantic_interval_reviewed':payload.get('semantic_interval_reviewed',False),'missing_evidence':'' if payload.get('semantic_interval_reviewed',False) else 'The operator has not reviewed the source interval semantics',
        'regions':payload.get('regions',[]),'alternatives':alternatives,'art_direction':{'exploration_id':packet['exploration_id'],'concepts':concepts,'windows':windows}}).model_dump(mode='json')
