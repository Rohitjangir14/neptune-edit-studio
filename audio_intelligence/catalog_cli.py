"""Agent/operator catalog interface. Declarations never acquire media or infer clearance.

python -m audio_intelligence.catalog_cli register --uri 'uploads/music.wav' --rights user_supplied --permission 'User grants use in this project'
python -m audio_intelligence.catalog_cli import-trends --file verified_snapshot.json
"""
import argparse
import json
from pathlib import Path
from .assets import register_audio
from .music_catalog import MusicCandidate,load_catalog
from .trends import TrendObservation
from editing_core.provenance import save_manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    register=sub.add_parser('register');register.add_argument('--uri',required=True)
    register.add_argument('--rights',required=True,choices=['reference','user_supplied','owned_cleared'])
    register.add_argument('--permission',default='');register.add_argument('--source-url',default='')
    ingest=sub.add_parser('import-trends');ingest.add_argument('--file',required=True)
    args=parser.parse_args();root=Path('data/music_selection')
    if args.command=='register':
        if args.rights!='reference' and not args.permission.strip():parser.error('Record the user/provider permission; catalog membership alone is not clearance')
        asset=register_audio(args.uri)
        candidate=MusicCandidate(recording_id=asset.fingerprint,title=asset.original_name,uri=asset.resolver_uri,
            content_sha256=asset.fingerprint,rights=args.rights,permission=args.permission,source_url=args.source_url)
        entries=[c for c in load_catalog() if c.recording_id!=candidate.recording_id]+[candidate]
        save_manifest(root/'catalog.json',{'version':1,'candidates':[c.model_dump() for c in entries]})
        print(candidate.model_dump_json(indent=2))
    else:
        supplied=json.loads(Path(args.file).read_text(encoding='utf-8-sig'))
        observations=[TrendObservation.model_validate(o) for o in supplied['observations']]
        current=root/'trends.json';payload=json.loads(current.read_text(encoding='utf-8-sig')) if current.exists() else {'version':1}
        payload['observations']=[o.model_dump(mode='json') for o in observations]
        payload['notice']='Imported provider/operator evidence; schema checks do not independently verify the claims. Selection checks freshness and scope at request time.'
        save_manifest(current,payload)
        print(f'Imported {len(observations)} observations; no media downloaded and no project changed.')

if __name__=='__main__':main()
