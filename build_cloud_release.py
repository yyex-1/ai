"""Build ONLY the full-platform synthetic cloud allowlist. Never upload."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent


def build(destination):
    manifest=json.loads((ROOT/'cloud-release-manifest.json').read_text(encoding='utf8'))
    files={name:name for name in manifest['files']}
    files.update(manifest['renamed_files'])
    destination=Path(destination).absolute()
    if destination.exists():raise ValueError('发布包已存在，请使用新文件名；不会覆盖回退包')
    blobs={}
    for source,target in files.items():
        path=ROOT/source
        if path.is_symlink() or path.resolve().parent!=ROOT or not path.is_file():
            raise ValueError('白名单文件无效或缺失：'+source)
        if Path(target).name!=target:raise ValueError('非法发布路径')
        blobs[target]=path.read_bytes()
    hashes={name:hashlib.sha256(body).hexdigest() for name,body in blobs.items()}
    destination.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(destination,'x',zipfile.ZIP_DEFLATED) as archive:
        for name,body in blobs.items():archive.writestr(name,body)
        archive.writestr('BUILD_HASHES.json',json.dumps(hashes,indent=2))
    with zipfile.ZipFile(destination) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist())==set(blobs)|{'BUILD_HASHES.json'}
        assert all(hashlib.sha256(archive.read(name)).hexdigest()==digest for name,digest in hashes.items())
    return {'files':len(blobs),'sha256':hashlib.sha256(destination.read_bytes()).hexdigest(),
            'code_only':True,'uploaded':False}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination')
    print(json.dumps(build(parser.parse_args().destination)))
