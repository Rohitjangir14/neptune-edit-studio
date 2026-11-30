"""Evidence-bound style sidecars on the existing sealed Reel session.

No model transport, project writer, colour math, cache, scheduler or renderer.
Actual edits still go through the existing finishing builder, dry run and receipt.
"""
import copy
from core_contracts import ColorSourceProfile
from color_vnext.source import validate_profile
from editing_core.adapters import legacy_state_to_timeline
from editing_core.provenance import content_sha256,object_sha256
from .style_library import knowledge,UNQUALIFIED
from .style_contracts import StyleRequest,StyleCompile,StylePreference,StyleReset

class StyleSession:
    def _style_run(self,rid,revision,*,editable=True):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        run=self.load(rid);self.fresh(run,revision)
        if run.get('kind')!='finishing':raise ValueError('Prepare current-edit finishing evidence for style review')
        if editable and run['phase'] not in ('evidence_ready','design_ready','draft_ready'):
            raise ValueError('Current finishing evidence is not ready')
        for iid,row in run['images'].items():
            if content_sha256(self.directory(rid)/'evidence'/(iid+'.png'))!=row['sha256']:
                raise ValueError('Style evidence pixels changed')
        return run

    def style_recommend(self,rid,payload):
        req=StyleRequest.model_validate(payload);run=self._style_run(rid,req.expected_revision)
        if not req.samples_reviewed:raise ValueError('Inspect the cited source samples before requesting a style direction')
        data=knowledge();styles={s['style_id']:s for s in data['styles']}
        family=[s for s in data['styles'] if s['family']==req.family]
        if not family:raise ValueError('Unknown style family')
        if any(s not in styles or styles[s]['family']!=req.family for s in req.preferred_style_ids):
            raise ValueError('Requested direction does not belong to the chosen family')
        if len(set(req.preferred_style_ids))!=len(req.preferred_style_ids):raise ValueError('Duplicate requested direction')
        clips={c.item_id:c for c in legacy_state_to_timeline(run['state']).track('video').items if c.enabled}
        if len({o.clip_id for o in req.observations})!=len(req.observations) or {o.clip_id for o in req.observations}!=set(clips):
            raise ValueError('Review every enabled shot exactly once')
        groups={};admission={};warnings=[]
        for o in req.observations:
            if len(set(o.image_ids))!=len(o.image_ids):raise ValueError('Duplicate source image citation')
            for iid in o.image_ids:
                if iid not in run['images'] or run['images'][iid].get('clip_id')!=o.clip_id:
                    raise ValueError('Style observations require that exact clip image evidence')
            if o.technical_correction_verified and len(o.technical_evidence.strip())<30:
                raise ValueError('A verified technical correction requires substantive reference evidence')
            group=groups.setdefault(o.group_id,{'group_id':o.group_id,'lighting':o.lighting,'clip_ids':[],'hero_clip_id':None})
            if group['lighting']!=o.lighting:raise ValueError('Different lighting intents need separate groups')
            if o.hero:
                if group['hero_clip_id']:raise ValueError('Choose only one hero per lighting group')
                group['hero_clip_id']=o.clip_id
            group['clip_ids'].append(o.clip_id)
            try:
                validate_profile(ColorSourceProfile.model_validate(run['profiles'][clips[o.clip_id].media_id]),'metadata_sdr')
                admission[o.clip_id]='metadata_sdr'
            except (ValueError,KeyError):
                admission[o.clip_id]='preserve_or_separately_review_source_interpretation'
            if o.lighting in ('unknown','sunset','night','intentionally_coloured'):
                warnings.append(o.clip_id+': preserve lighting intent; automatic white-balance/exposure matching is not authorized.')
        if any(g['hero_clip_id'] is None for g in groups.values()):raise ValueError('Choose a reviewed hero for every lighting group')
        # No demographic, facial, colour-statistical or semantic model inference.
        # Explicit named choices come first; otherwise intent words are only text preferences.
        words=set(req.intent.lower().split())
        family.sort(key=lambda s:(0 if s['style_id'] in req.preferred_style_ids else 1,
                                  -len(words & set(s['name'].lower().split())),s['name']))
        if req.preferred_style_ids:
            order={sid:i for i,sid in enumerate(req.preferred_style_ids)}
            family.sort(key=lambda s:(order.get(s['style_id'],99),s['name']))
        blocked=[name for name in req.essential_effects if name not in ('clean_cut','editable_colour','manual_framing','reviewed_titles')]
        cards=[]
        for s in family[:3]:
            cards.append({'style_id':s['style_id'],'name':s['name'],'family':s['family'],
                          'eligible':not blocked,'blocked_essential_effects':blocked,
                          'basis':'rule_recommendation_from_explicit_intent_and_reviewer_observations',
                          'why':'Chosen family and written intent, with '+str(len(groups))+' explicitly reviewed lighting groups. This is a proposed direction, not an aesthetic score.',
                          'dimensions':s['dimensions'],'omitted_unqualified_effects':list(UNQUALIFIED),
                          'execution':'Existing finishing colour/framing, reviewed Type and audio; timing and existing soundtrack remain preserved.',
                          'cost':'Reuses existing three-sample shot evidence and at most two finishing movie versions; CPU cost is not benchmarked.',
                          'limits':['No automatic action, identity, audio/phrase or continuous-video understanding.',
                                    'Pacing/transition/text direction is guidance; existing specialist reviews are still required.',
                                    'All numeric controls require explicit review; no style-name LUT is applied.']})
        if req.colour_critical:warnings.append('Colour-critical mode preserves current grades; selective product/garment recolouring is not implemented by this workflow.')
        record={'policy':'reviewed-style-direction-1','library_fingerprint':data['fingerprint'],
                'project_identity':run['project_identity'],'revision':req.expected_revision,
                'request':req.model_dump(mode='json'),'groups':list(groups.values()),'colour_admission':admission,
                'evidence_sha256':object_sha256(run['images']),'recommendations':cards,'warnings':warnings,
                'human_acceptance':False,'coverage':'Explicit reviewer declarations on cited stills; no continuous review or hearing claimed.'}
        record['receipt_sha256']=object_sha256(record)
        run['style_review']=record
        # Old rendered designs/receipts remain intact; a recommendation alone makes no edit.
        self.save(run);return self.public(run)

    def _style_receipt(self,run,receipt,style_id):
        review=run.get('style_review')
        if not review:raise ValueError('Prepare style recommendations first')
        sealed={k:v for k,v in review.items() if k!='receipt_sha256'}
        if receipt!=review['receipt_sha256'] or object_sha256(sealed)!=receipt:
            raise ValueError('Style recommendation receipt changed')
        if review['library_fingerprint']!=knowledge()['fingerprint'] or review['evidence_sha256']!=object_sha256(run['images']):
            raise ValueError('Style knowledge or source evidence changed; review again')
        card=next((c for c in review['recommendations'] if c['style_id']==style_id),None)
        if not card or not card['eligible']:raise ValueError('Style direction is unavailable or requires an unqualified essential effect')
        return review,card

    def style_propose(self,rid,payload):
        req=StyleCompile.model_validate(payload);run=self._style_run(rid,req.expected_revision)
        review,card=self._style_receipt(run,req.recommendation_receipt,req.style_id)
        if not req.controls_reviewed or not req.omitted_effects_acknowledged:
            raise ValueError('Review the exact editable controls and omitted effects before preparing a design')
        if req.proposal.expected_revision!=req.expected_revision:raise ValueError('Stale style proposal revision')
        clips={c.item_id:c for c in legacy_state_to_timeline(run['state']).track('video').items if c.enabled}
        if {s.clip_id for s in req.proposal.shots}!=set(clips):raise ValueError('Style proposal must preserve or review every shot')
        observations={o['clip_id']:o for o in review['request']['observations']}
        for shot in req.proposal.shots:
            o=observations[shot.clip_id]
            if set(shot.image_ids)!=set(o['image_ids']):raise ValueError('Style proposal citations differ from the reviewed observations')
            if shot.color is None:continue
            if review['request']['colour_critical']:raise ValueError('Colour-critical style review preserves all current grades')
            if o['lighting'] in ('unknown','sunset','night','intentionally_coloured') and not o['technical_correction_verified']:
                previous=(clips[shot.clip_id].properties.get('sequence_color') or {}).get('vnext') or {}
                t=previous.get('technical') or {}
                if any(getattr(shot.color.technical,k)!=t.get(k,default) for k,default in (('red_gain',1),('blue_gain',1),('exposure_ev',0))):
                    raise ValueError('Intentional or uncertain lighting requires verified evidence before technical exposure/white-balance correction')
        if review['request']['text_preference']=='none' and req.proposal.typography:raise ValueError('No-text style preference protects this proposal')
        context={'policy':review['policy'],'style_id':card['style_id'],'style_name':card['name'],
                 'recommendation_receipt':req.recommendation_receipt,'library_fingerprint':review['library_fingerprint'],
                 'actor':req.proposal.actor.model_dump(mode='json'),'reviewer':review['request']['actor'],
                 'intent':review['request']['intent'],'groups':review['groups'],'observations':review['request']['observations'],
                 'pace':review['request']['pace'],'text_preference':review['request']['text_preference'],
                 'omitted_effects':card['omitted_unqualified_effects'],'human_acceptance':False,
                 'adjustments':'Exact existing FinishProposal controls are compiled; style names do not supply numeric grades.'}
        return self.finish_propose(rid,req.proposal,_style_context=context)

    def style_preference(self,rid,payload):
        req=StylePreference.model_validate(payload);run=self._style_run(rid,req.expected_revision)
        review,card=self._style_receipt(run,req.recommendation_receipt,req.style_id)
        if not req.permission:raise ValueError('Explicit permission is required to save a style preference')
        # Intentionally scoped to this review; never silently generalized to other work.
        run['style_preference']={'style_id':card['style_id'],'family':card['family'],'intent':review['request']['intent'],
                                 'reason':req.reason,'actor':req.actor.model_dump(mode='json'),
                                 'scope':'this_review_only','reuse_permission':True,'receipt':req.recommendation_receipt}
        self.save(run);return self.public(run)

    def style_reset(self,rid,payload):
        # Forgetting consented preference data is not a project mutation. Like
        # cancellation, it must remain possible after source/code/project changes.
        req=StyleReset.model_validate(payload);run=self.load(rid)
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        if run.get('kind')!='finishing':raise ValueError('Unknown finishing style review')
        if req.expected_revision!=run.get('applied_revision',run['request']['expected_revision']):raise ValueError('Stale review revision')
        run.pop('style_preference',None);self.save(run);return self.public(run)
