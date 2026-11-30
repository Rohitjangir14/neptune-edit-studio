"""Explicit admission to Neptune's existing decoded-RGB SDR path."""
def validate_profile(profile,interpretation):
    from core_contracts import ColorTransfer,ColorPrimaries
    if profile.status.value=='CONFLICTING_METADATA':raise ValueError('VNext abstains: conflicting source metadata needs an explicit resolved profile')
    if profile.camera_log_profile or profile.hdr_classification.value not in ('SDR','UNKNOWN'):
        raise ValueError('VNext abstains: RAW/log/HDR requires a verified high-depth input transform')
    if profile.transfer not in (ColorTransfer.BT709,ColorTransfer.BT601,ColorTransfer.SRGB,ColorTransfer.UNSPECIFIED):
        raise ValueError('VNext abstains: unsupported source transfer')
    if profile.primaries not in (ColorPrimaries.BT709,ColorPrimaries.BT601_NTSC,ColorPrimaries.BT601_PAL,ColorPrimaries.SRGB,ColorPrimaries.UNSPECIFIED):
        raise ValueError('VNext abstains: unsupported source primaries')
    uncertain=profile.transfer==ColorTransfer.UNSPECIFIED or profile.primaries==ColorPrimaries.UNSPECIFIED or profile.status.value in ('UNKNOWN','INFERRED') or profile.detection_confidence<.75
    if uncertain and interpretation!='reviewed_sdr_assumption':
        raise ValueError('Unspecified source requires an explicit reviewed SDR assumption')
    return 'assumed_sdr' if uncertain else 'metadata_sdr'
