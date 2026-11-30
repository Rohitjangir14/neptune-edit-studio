"""Scene-local continuity and restrained/strong source-adaptive sequence looks."""
import math,numpy as np
from editing_core.actions import EditAction,EditPlan
from editing_core.engine import EditEngine
from editing_core.provenance import object_sha256
from .contracts import Grade
from .analysis import analyze
POLICY='sequence-color-director-v1-rendered-finish'
from .finish_search import choose
def plan(state,evidence=None,intent=''):
 evidence=evidence or analyze(state)
 if evidence['revision']!=state['revision']:raise ValueError('Stale sequence analysis')
 shots=evidence['shots'];decisions=[];actions=[];finish_reports=[]
 if state.get('color_grading',{}).get('enabled'):raise ValueError('Sequence Color requires the global legacy grade to be bypassed explicitly; frozen Color V4.1 is not silently replaced or stacked')
 groups=[]
 for shot in shots:
  m=shot['metrics'];night=m['p50']<.22 and m['p90']<.65
  # Adjacent compatible groups; daylight and dark event lighting never share an anchor.
  candidates=[g for g in groups if g['night']==night and np.abs(np.array(g['hues'])-m['hues']).sum()<.75 and shot['start_us']-g['end_us']<12000000]
  if candidates:g=candidates[-1]
  else:g={'id':'group_'+str(len(groups)+1),'night':night,'hues':m['hues'],'shots':[],'end_us':shot['end_us']};groups.append(g)
  g['shots'].append(shot);g['end_us']=shot['end_us'];shot={**shot,'group_id':g['id']}
 for group in groups:
  members=group['shots'];stable=[s for s in members if s['metrics']['temporal_luma_spread']<.12 and s['metrics']['clipped']<.08]
  anchor=sorted(stable or members,key=lambda s:(abs(s['metrics']['midtone']-np.median([x['metrics']['midtone'] for x in members])),s['shot_id']))[0]
  target=anchor['metrics'];night=group['night']
  # A single shared aesthetic direction; shot need controls its amplitude.
  look='night_depth' if night else 'natural_daylight'
  compressed=(not night and len(members)>=3 and all(s['metrics']['p05']>.16 and s['metrics']['p99']<.9 and s['metrics']['colored_fraction']<.25 for s in members))
  range_black=min(.16,min(s['metrics']['p05'] for s in members)*.5) if compressed else 0
  range_white=max(.86,float(np.median([s['metrics']['p99'] for s in members]))+.1) if compressed else 1
  for shot in members:
   m=shot['metrics'];colored=m['colored_fraction']>.24 or m['temporal_hue_spread']>.14
   stable_scene=m['temporal_luma_spread']<.09 and target['temporal_luma_spread']<.09
   similar=np.abs(np.array(m['hues'])-target['hues']).sum()<.3
   neutral=m['neutral_fraction']>.2 and target['neutral_fraction']>.2
   ratio=target['midtone']/max(m['midtone'],.025);mismatch=abs(math.log2(max(.01,ratio)))>.18
   classification='CREATIVE_INTENTIONAL_LIGHTING' if colored else 'UNCERTAIN'
   exposure=0.;black=0.;br=bb=1.;reasons=[]
   if not colored and neutral and stable_scene and similar and len(members)>1 and mismatch:
    classification='TECHNICAL_MISMATCH';exposure=float(np.clip(math.log2(ratio)*.55,-.35,.35));black=min(.012,max(0,m['p05']-target['p05'])*.35)
    reasons.append('Stable, low-chroma comparable shots support a bounded luminance correction toward a local anchor; framing/content remains a confounder.')
   else:reasons.append('No reliable technical match is established; preserve scene exposure differences and avoid histogram forcing.')
   # No gray-world WB: a near-neutral region alone does not prove it is an achromatic object.
   reasons.append('White balance remains unchanged: no verified neutral reference or camera calibration evidence.')
   flatness=float(np.clip((.75-(m['p90']-m['p05']))/.55,0,1))
   contrast=(.45+.55*flatness) if night else (.18+.55*flatness)
   midtone=(.095+.045*flatness) if night else (.01+.025*flatness)
   if m['black_fraction']>.2:contrast*=.65
   richness=float(np.clip((.65-m['saturation'])*.36,0,.2))
   if compressed:reasons.append('All scene-group samples share raised blacks and a limited upper range; apply bounded shared range recovery, not different histogram targets per shot. Haze or deliberate faded styling remains a possible confounder.')
   grade=Grade(range_black=range_black,range_white=range_white,source_sha256=shot['source_sha256'],profile=shot['profile'],exposure=exposure,black=black,balance_r=br,balance_b=bb,
    contrast=contrast,midtone=midtone,richness=richness,shoulder=.25+.35*min(1,m['clipped']*10),shadow_tone=.006 if night else 0,
    group_id=group['id'],look=look,evidence={'policy':POLICY,'analysis_key':shot['key'],'anchor':anchor['shot_id'],'classification':classification,'reasons':reasons,'intent':intent})
   row={'shot_id':shot['shot_id'],'clip_ids':shot['clip_ids'],'start_us':shot['start_us'],'end_us':shot['end_us'],'group_id':group['id'],'reference_shot':anchor['shot_id'],'classification':classification,'classification_is_inference':True,'reasons':reasons,'look':look,'grade':grade.model_dump(mode='json'),'decision':'preserve_locked_or_manual' if shot['protected'] else 'apply'}
   decisions.append(row)
  local=[d for d in decisions if d['group_id']==group['id']]
  finish_reports.append({'group_id':group['id'],**choose(local,members)})
 for row in decisions:
  if row['decision']=='apply':
   grade=row['grade']
   actions.append(EditAction(action_id='seq_'+object_sha256({'shot':row['shot_id'],'grade':grade})[:20],action_type='SET_SEQUENCE_COLOR',target_ids=row['clip_ids'],parameters={'grade':grade},created_at=0,origin='rule',reason='Sequence-local color continuity and coherent '+row['look'],confidence=.75,evidence=[{'analysis_key':grade['evidence']['analysis_key'],'classification':row['classification']}]))
 plan=EditPlan(plan_id='seq_'+object_sha256({'revision':state['revision'],'actions':[a.model_dump(mode='json') for a in actions]})[:20],expected_revision=state['revision'],actions=actions,origin='rule',summary='Sequence color: editable shot balance and shared creative direction')
 check=EditEngine().validate(state,plan)
 if not check['valid']:raise ValueError(check)
 return {'plan':plan.model_dump(mode='json'),'report':{'policy':POLICY,'decisions':sorted(decisions,key=lambda d:d['start_us']),'analysis_seconds':evidence['wall_seconds'],'cache_hits':sum(s['cache_hit'] for s in shots),'groups':len(groups),'creative_search':finish_reports}}
