"""Bounded rendered-sample search for a shared creative amount.

Technical matching and lighting uncertainty are not aesthetic abstention. Score
only observable tonal support; do not claim semantic skin or scene understanding.
The chosen parameters remain ordinary editable Grade values, with no new render path.
"""
from pathlib import Path
import cv2
import numpy as np

from .contracts import Grade
from .processing import process, W


def candidate(base, amount):
    value = base.model_dump(mode='json')
    # Higher midtone separation should not be cancelled by stronger toe contrast.
    value['midtone'] = float(min(.28, base.midtone * amount))
    value['contrast'] = float(base.contrast * min(1, amount) / max(1, amount))
    value['richness'] = float(base.richness * min(1, amount))
    value['shadow_tone'] = float(base.shadow_tone * min(1, amount))
    return Grade.model_validate(value)


def choose(rows, shots):
    """One amount per local group; reject any candidate unsafe in any sampled shot."""
    by_id = {s['shot_id']: s for s in shots}
    samples = []
    for row in rows:
        if row['decision'] != 'apply':
            continue
        shot = by_id[row['shot_id']]
        grade = Grade.model_validate(row['grade'])
        for item in shot.get('samples', []):
            frame = cv2.imread(str(Path(item['frame'])))
            if frame is None:
                return {'status': 'unavailable', 'reason': 'Missing cached source sample; retain current finish.'}
            h, w = frame.shape[:2]
            frame = cv2.resize(frame, (max(1, round(w * 144 / max(h, w))), max(1, round(h * 144 / max(h, w)))), interpolation=cv2.INTER_AREA)
            # Retain technical/range corrections while isolating the creative choice.
            reference = process(frame, candidate(grade, 0))[..., ::-1].astype(np.float32) / 255
            y = reference @ W
            support = (y > .06) & (y < .55)
            middle = float(np.median(y[support])) if support.any() else .55
            occupancy = float(support.mean())
            # Dim recoverable midtones support shaping; near-black silhouettes do
            # not establish subject detail. Healthy bright frames support restraint.
            need = float(np.clip((.30 - middle) / .22, 0, 1)) * min(1, occupancy / .25)
            metrics = shot['metrics']
            flat = float(np.clip((.55 - (metrics['p90'] - metrics['p05'])) / .35, 0, 1))
            desired_lift = .075 * need
            desired_span = 1.3 * desired_lift + .025 * flat * (1 - need)
            samples.append((frame, grade, reference, y, support, desired_lift, desired_span))
    if not samples:
        return {'status': 'unavailable', 'reason': 'No rendered evidence; retain current finish.'}

    candidates = []
    for amount in (0., .5, 1., 1.5, 2.):
        losses, violations = [], []
        for frame, grade, reference, y, support, lift, span in samples:
            out = process(frame, candidate(grade, amount))[..., ::-1].astype(np.float32) / 255
            out_y = out @ W
            delta = float(np.median(out_y[support] - y[support])) if support.any() else 0
            # Evaluate tone separation at the same source pixel support, not by
            # making different compositions' histograms equal.
            spread = float(np.quantile(out_y, .9) - np.quantile(out_y, .1) - np.quantile(y, .9) + np.quantile(y, .1))
            peak = reference.max(2)
            clipped_delta = float((out.max(2) >= .995).mean() - (peak >= .995).mean())
            crushed_delta = float((out.max(2) < .02).mean() - (peak < .02).mean())
            saturated = (peak - reference.min(2)) / np.maximum(peak, .001) > .5
            hsv_a = cv2.cvtColor(reference, cv2.COLOR_RGB2HSV)
            hsv_b = cv2.cvtColor(out, cv2.COLOR_RGB2HSV)
            hues = np.abs(hsv_a[..., 0] - hsv_b[..., 0])
            hues = np.minimum(hues, 360 - hues)
            hue_error = float(np.quantile(hues[saturated & (peak > .12)], .95)) if np.any(saturated & (peak > .12)) else 0
            dark = y < .02
            dark_lift = float(np.quantile(out_y[dark] - y[dark], .95)) if dark.any() else 0
            if clipped_delta > .002 or crushed_delta > .015 or hue_error > 5 or dark_lift > .025:
                violations.append({'clipping_increase': clipped_delta, 'black_loss': crushed_delta, 'hue_error_degrees': hue_error, 'deep_shadow_lift': dark_lift})
            losses.append(abs(delta - lift) + .5 * abs(spread - span))
        # A small complexity cost breaks near-ties toward restraint. It must not
        # overpower a supported, visible improvement on dim material.
        score = float(np.mean(losses) + .25 * np.max(losses) + .0005 * amount)
        candidates.append({'amount': amount, 'score': score, 'rejected_samples': len(violations), 'violations': violations})
    eligible = [c for c in candidates if not c['rejected_samples']]
    if not eligible:
        return {'status': 'abstained', 'reason': 'Every candidate violates sampled color constraints.', 'candidates': candidates}
    selected = min(eligible, key=lambda c: (c['score'], c['amount']))
    for row in rows:
        if row['decision'] == 'apply':
            row['grade'] = candidate(Grade.model_validate(row['grade']), selected['amount']).model_dump(mode='json')
            row['grade']['evidence']['creative_search'] = {'amount': selected['amount'], 'sample_count': len(samples), 'score': selected['score']}
            row['reasons'].append('Rendered group candidates compare supported midtone separation, black retention, highlights and colored-light hue. Selected creative amount: ' + str(selected['amount']) + '; technical uncertainty remains unchanged.')
    return {'status': 'selected', 'amount': selected['amount'], 'sample_count': len(samples), 'candidates': candidates}

