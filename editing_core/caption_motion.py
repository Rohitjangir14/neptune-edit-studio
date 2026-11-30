"""Optional caption animation snapshots on saved caption/word clocks.

No recognition, alignment, text rewrite or project persistence lives here.
"""
from typing import Literal
from pydantic import Field
from typography_intelligence.contracts import Strict

KINDS=('phrase_fade','phrase_slide','active_colour','active_box','cumulative_reveal','cumulative_pop','active_pop','word_spotlight')
TIMED=frozenset(KINDS[2:])

class CaptionMotion(Strict):
    version:Literal['caption-motion-v1']='caption-motion-v1'
    kind:Literal['phrase_fade','phrase_slide','active_colour','active_box','cumulative_reveal','cumulative_pop','active_pop','word_spotlight']
    support:Literal['none','outline','panel']='none'
    words_sha256:str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$')
    reduced_motion:bool=False

def token_clocks(item):
    from substile.src.text_core import join_words_for_display
    if join_words_for_display([word.word for word in item.words])!=item.text:
        raise ValueError('Review exact caption text/word correspondence before word animation')
    tokens=item.text.split();rows=[]
    for i,word in enumerate(item.words):
        if word.end_us<=word.start_us or not item.timeline_start_us<=word.start_us<word.end_us<=item.timeline_end_us:
            raise ValueError('Word animation needs positive saved word intervals inside the phrase')
        before=join_words_for_display([w.word for w in item.words[:i]]).split()
        after=join_words_for_display([w.word for w in item.words[:i+1]]).split()
        if len(after)-len(before)>1:raise ValueError('A saved word record contains multiple display tokens; review alignment')
        token=len(after)-1
        if token<0:raise ValueError('A saved word has no display token')
        if rows and rows[-1]['token']==token:
            rows[-1]['end_us']=max(rows[-1]['end_us'],word.end_us)
        else:rows.append({'token':token,'start_us':word.start_us,'end_us':word.end_us})
    if [row['token'] for row in rows]!=list(range(len(tokens))):raise ValueError('Saved words do not map one-to-one to shaped display tokens')
    if any(a['start_us']>b['start_us'] or a['end_us']>b['start_us'] for a,b in zip(rows,rows[1:])):
        raise ValueError('Resolve overlapping word intervals before synchronized animation')
    return rows

def validate_binding(timeline,item,motion):
    if motion.kind not in TIMED:return
    from .caption_design import word_fingerprint
    from .caption_editing import validate_caption_binding
    if motion.words_sha256!=word_fingerprint(item):raise ValueError('Caption animation word records changed; clear or reapply the reviewed template')
    if validate_caption_binding(timeline,item) is None and item.metadata.get('caption_alignment_review_v1',{}).get('verifier')!='explicit_user':
        raise ValueError('Verify legacy word times against audio before synchronized caption animation')
    token_clocks(item)

def state(item,motion,now):
    """Output-clock state; phase holds reuse one raster rather than one per frame."""
    if motion.reduced_motion:return (None,len(item.text.split()),1.,1.,0.)
    elapsed=now-item.timeline_start_us;duration=item.timeline_end_us-item.timeline_start_us
    enter=min(160000,round(duration*.22));leave=min(100000,round(duration*.12))
    opacity=min(1.,max(0.,elapsed/max(1,enter)),max(0.,(duration-elapsed)/max(1,leave))) if motion.kind.startswith('phrase_') else 1.
    slide=(1-min(1.,max(0.,elapsed/max(1,enter))))**2 if motion.kind=='phrase_slide' else 0.
    active=None;visible=len(item.text.split());factor=1.
    if motion.kind in TIMED:
        clocks=token_clocks(item);active=next((row['token'] for row in clocks if row['start_us']<=now<row['end_us']),None)
        if motion.kind.startswith('cumulative_'):visible=sum(row['start_us']<=now for row in clocks)
        selected=next((row for row in reversed(clocks) if row['start_us']<=now),None) if motion.kind=='cumulative_pop' else next((row for row in clocks if row['token']==active),None)
        if selected and motion.kind in ('cumulative_pop','active_pop'):
            span=(item.timeline_end_us if motion.kind=='cumulative_pop' else selected['end_us'])-selected['start_us'];age=now-selected['start_us']
            arrive=min(75000,round(span*.25));settle=min(150000,round(span*.5))
            if age<arrive:factor=.88+(1.055-.88)*(1-(1-age/max(1,arrive))**2)
            elif age<settle:factor=1.055+(1-1.055)*(1-(1-(age-arrive)/max(1,settle-arrive))**2)
            active=selected['token']
    return active,visible,round(factor,6),round(opacity,6),round(slide,6)
