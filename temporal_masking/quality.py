"""Observable failure components; these gates do not certify matting aesthetics."""
import cv2,numpy as np
from .contracts import Quality

def geometry(alpha):
    m=(alpha>127).astype(np.uint8);x,y,w,h=cv2.boundingRect(m);hh,ww=m.shape
    if not w or not h:return None,None
    moments=cv2.moments(m)
    return (x/ww,y/hh,(x+w)/ww,(y+h)/hh),(moments['m10']/moments['m00']/ww,moments['m01']/moments['m00']/hh)

class Observer:
    def __init__(self):self.previous=None;self.lost=False;self.differences=[]
    def assess(self,rgb,occupancy,alpha,presence_logit,*,refined,points=None):
        h,w=occupancy.shape;ratio=min(1,256/max(h,w));size=(max(1,round(w*ratio)),max(1,round(h*ratio)))
        gray=cv2.resize(cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY),size)
        mask=cv2.resize((occupancy>127).astype(np.uint8),size,interpolation=cv2.INTER_NEAREST)
        soft=cv2.resize(alpha.astype(np.float32)/255,size,interpolation=cv2.INTER_AREA)
        area=float(mask.mean());measure={'area_fraction':area,'presence_logit':float(presence_logit),'flow_warp_iou':None,'flow_consistent_fraction':None,'scene_difference':None,'prompt_agreement':None,'refined_alpha':refined}
        reasons=[];decision='USE';identity='visible'
        if points:
            agreement=np.mean([bool(occupancy[min(h-1,round(p.y*(h-1))),min(w-1,round(p.x*(w-1)))]>127)==p.foreground for p in points])
            measure['prompt_agreement']=float(agreement)
            if agreement<1:reasons.append('prompt_not_satisfied');decision='ABSTAIN';self.lost=True
        if presence_logit<=0 or area<.0005:
            reasons.append('object_absent_or_too_small');decision='ABSTAIN';self.lost=True
        if area>.98:reasons.append('foreground_fills_frame_check_target');decision='ADJUST'
        if self.previous:
            prev,pmask,palpha=self.previous
            difference=float(np.mean(np.abs(gray.astype(float)-prev))/255);measure['scene_difference']=difference
            flow=cv2.calcOpticalFlowFarneback(gray,prev,None,.5,3,15,3,5,1.2,0)
            back=cv2.calcOpticalFlowFarneback(prev,gray,None,.5,3,15,3,5,1.2,0)
            yy,xx=np.indices(gray.shape,dtype=np.float32);mx=xx+flow[...,0];my=yy+flow[...,1]
            warped=cv2.remap(pmask,mx,my,cv2.INTER_NEAREST,borderMode=cv2.BORDER_CONSTANT)
            reverse=cv2.remap(back,mx,my,cv2.INTER_LINEAR,borderMode=cv2.BORDER_CONSTANT)
            consistent=np.linalg.norm(flow+reverse,axis=2)<1.5
            valid=(mx>=0)&(mx<gray.shape[1]-1)&(my>=0)&(my<gray.shape[0]-1)
            union=(warped>0)|(mask>0);intersection=(warped>0)&(mask>0)
            iou=float(intersection.sum()/max(1,union.sum()));measure['flow_warp_iou']=iou
            fraction=float((consistent&valid&union).sum()/max(1,union.sum()));measure['flow_consistent_fraction']=fraction
            # A centered subject can retain substantial mask IoU across a cut.
            # Compare abrupt image change with recent motion, independently of
            # object presence. Ambiguous flashes also require a fresh review.
            recent=float(np.median(self.differences[-8:])) if self.differences else 0
            abrupt=difference>.12 and difference>max(.02,recent)*4 and fraction<.65 and iou<.8
            measure['scene_change_ratio']=difference/max(.02,recent)
            warped_alpha=cv2.remap(palpha,mx,my,cv2.INTER_LINEAR,borderMode=cv2.BORDER_CONSTANT)
            edge=((soft>.02)&(soft<.98))|((warped_alpha>.02)&(warped_alpha<.98))
            edge &= valid & consistent
            residual=float(np.abs(soft-warped_alpha)[edge].mean()) if edge.any() else 0.
            measure['alpha_edge_warp_error']=residual
            measure['alpha_edge_samples']=float(edge.sum())
            if abrupt or (difference>.28 and iou<.4):reasons.append('scene_discontinuity');decision='ABSTAIN';self.lost=True
            elif iou<.35:reasons.append('identity_motion_disagreement');decision='ABSTAIN';self.lost=True
            elif iou<.8 or fraction<.65:reasons.append('temporal_edge_or_motion_uncertainty');decision='ADJUST';identity='uncertain'
            if residual>.2 and decision=='USE':
                reasons.append('alpha_boundary_temporal_change');decision='ADJUST';identity='uncertain'
            self.differences.append(difference)
            self.differences=self.differences[-8:]
        if self.lost:
            decision='ABSTAIN';identity='lost'
            if 'object_absent_or_too_small' not in reasons:reasons.append('identity_requires_new_prompt_after_loss')
        elif not refined:
            decision='ADJUST';reasons.append('binary_boundary_not_alpha_matte')
        self.previous=(gray,mask,soft)
        return Quality(decision=decision,identity=identity,reasons=reasons,measurements=measure,method='component-gates-v2')
