"""Build a local allowlisted release. It never uploads or deploys anything."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

ROOT=Path(__file__).resolve().parent


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,default=ROOT/'dist'/'xuexu-round3-code.zip')
    args=parser.parse_args()
    names=json.loads((ROOT/'release-manifest.json').read_text(encoding='utf-8'))['files']
    paths={}
    for name in names:
        path=(ROOT/name).resolve()
        if path.parent!=ROOT or path.is_symlink() or not path.is_file():
            raise SystemExit('Release allowlist contains an invalid or missing file.')
        paths[name]=path
    if args.output.exists():
        raise SystemExit('Output already exists; choose a new file name. Nothing overwritten.')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    manifest={name:hashlib.sha256(path.read_bytes()).hexdigest() for name,path in paths.items()}
    with zipfile.ZipFile(args.output,'x',zipfile.ZIP_DEFLATED) as archive:
        for name,path in paths.items():archive.write(path,name)
        archive.writestr('BUILD_HASHES.json',json.dumps(manifest,indent=2))
    with zipfile.ZipFile(args.output) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist())==set(names)|{'BUILD_HASHES.json'}
        assert all(hashlib.sha256(archive.read(n)).hexdigest()==h for n,h in manifest.items())
    print('Built and verified local code-only release: '+str(args.output.resolve()))
    print(f'{len(names)} allowlisted files; no database, secrets, private timetable or audit evidence.')


if __name__=='__main__':main()
