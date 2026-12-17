"""Offline product starter and pre-admission checks, no trigger or activation capability."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
POLICY = 'docs/standards/ci-cd-release-operation-policy.md'
PROFILE = 'ci/product.json'
REQUIRED = frozenset('schema product repository sourceId branch sourceJob scmCredentialId owner '
                     'versionFile lockFiles toolchainImage artifactNamespace requiredTests delivery'.split())
DELIVERY = frozenset('candidateJob coordinatorJob ownerJob rollbackJob registry project '
                     'pullCredentialId pushCredentialId evidenceCredentialId'.split())
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,95}')
PRODUCT = re.compile(r'[a-z][a-z0-9-]{1,62}')
PIN = re.compile(r'[0-9a-f]{40}')
AGENT = re.compile(r'[a-z0-9.-]+(?::[1-9][0-9]{0,4})?/(?:[a-z0-9_-]+/)*[a-z0-9_.-]+@sha256:[0-9a-f]{64}')


def require(ok, field):
    if not ok:
        raise ValueError('Invalid or missing '+field)


def unique(pairs):
    result = dict(pairs)
    require(len(pairs)==len(result), 'unique JSON keys')
    return result


def parse(raw):
    require(0<len(raw)<=65536,'profile size')
    return json.loads(raw, object_pairs_hook=unique)


def name(s):
    return type(s) is str and ID.fullmatch(s) and '..' not in s


def path(s):
    return (type(s) is str and len(s)<=240 and str(PurePosixPath(s))==s and
            all(name(v) and v!='.git' for v in s.split('/')))


def names(v, check):
    return type(v) is list and 0<len(v)<=32 and all(check(s) for s in v) and len(set(v))==len(v)


def validate(p):
    require(type(p) is dict and set(p)==REQUIRED and p['schema']=='jenkins-product/v1','profile schema')
    product=p['product']
    require(type(product) is str and PRODUCT.fullmatch(product),'product')
    repo=p['repository']
    require(type(repo) is str and re.fullmatch(r'https://github[.]com/[A-Za-z0-9_-]+/'+
            re.escape(product)+r'[.]git',repo),'repository identity')
    require(p['branch'] in ('main','develop') and p['sourceJob']==product+'/'+p['branch'],'source job')
    require(p['sourceId']==product+'-github' and name(p['scmCredentialId']) and name(p['owner']),'SCM and owner')
    require(p['artifactNamespace']==product,'artifact namespace')
    require(path(p['versionFile']) and names(p['lockFiles'],path) and
            p['versionFile'] not in p['lockFiles'],'version and locks')
    require(names(p['requiredTests'],name),'test identities')
    require(type(p['toolchainImage']) is str and AGENT.fullmatch(p['toolchainImage']) and
            not p['toolchainImage'].endswith('0'*64),'toolchain digest')
    d=p['delivery']
    if d is not None:
        require(type(d) is dict and set(d)==DELIVERY and d['project']==product and
                d['candidateJob']==product+'/prod','delivery identity')
        for k in ('coordinatorJob','ownerJob','rollbackJob'):
            require(path(d[k]) and d[k].split('/')[-1].startswith(product+'-'), k)
        ids=[p['scmCredentialId'],d['pullCredentialId'],d['pushCredentialId'],d['evidenceCredentialId']]
        require(names(ids,name) and len({d[k] for k in ('coordinatorJob','ownerJob','rollbackJob')})==3,
                'independent jobs and credentials')
        require(type(d['registry']) is str and re.fullmatch(r'[a-z0-9.-]+(?::[1-9][0-9]{0,4})?',d['registry']),
                'approved registry name')
    return p


def git(repo,*args):
    return subprocess.run(['/usr/bin/git','--no-replace-objects','-C',str(repo),'-c','core.hooksPath=/dev/null',
                           '-c','protocol.allow=never',*args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=12, check=True,env=dict(PATH='/usr/bin:/bin',
                          GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM='1',GIT_TERMINAL_PROMPT='0',
                          GIT_NO_LAZY_FETCH='1',GIT_OPTIONAL_LOCKS='0')).stdout


def read(root, name, limit=131072):
    file=root/name
    st=file.lstat()
    require(file.resolve(strict=True)==file and stat.S_ISREG(st.st_mode) and st.st_nlink==1 and
            0<st.st_size<=limit, 'regular file '+name)
    return file.read_bytes()


def library(approved):
    require(type(approved) is str and PIN.fullmatch(approved) and approved!='0'*40 and
            git(ROOT,'rev-parse','HEAD').strip()==approved.encode() and
            not git(ROOT,'status','--porcelain','--untracked-files=all'), 'clean reviewed Library revision')
    for file in ['starter/admission.py','vars/registeredProductSource.groovy','src/shiba/source/ProductRoute.groovy',
                 *['starter/template/'+item for item in ('AGENTS.md','Jenkinsfile',POLICY)]]:
        require(git(ROOT,'cat-file','blob',approved+':'+file)==read(ROOT,file), 'tracked '+file)
    return approved


def render(p, revision):
    validate(p)
    require(type(revision) is str and PIN.fullmatch(revision) and revision!='0'*40,'Library revision')
    result = {PROFILE:(json.dumps(p,sort_keys=True,indent=2)+'\n').encode()}
    fields = dict(PRODUCT=p['product'], REPOSITORY=p['repository'], JOB=p['sourceJob'],
                  OWNER=p['owner'], VERSION=p['versionFile'], TESTS='、'.join(p['requiredTests']),
                  DELIVERY='待獨立審查' if p['delivery'] else '未申請', LIBRARY=revision)
    for file in ('AGENTS.md','Jenkinsfile',POLICY):
        body=read(HERE/'template',file).decode()
        for k,v in fields.items():
            body=body.replace('@@'+k+'@@',v)
        require('@@' not in body, 'unfilled template')
        result[file]=body.encode()
    return result


def initialize(dest, files):
    require(dest.is_absolute() and dest.parent.resolve(strict=True)==dest.parent and
            not os.path.lexists(dest), 'new destination')
    dest.mkdir(mode=0o700)
    for name,data in files.items():
        path=dest/name
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open('xb') as f:
            f.write(data)


def check(dest, profile, revision):
    """Compare to a separately supplied owner profile. No workspace parameters select workers."""
    for file,data in render(profile,revision).items():
        body=read(dest,file)
        require(body==data or (file in ('AGENTS.md',POLICY) and body.startswith(data+b'\n')),file)
    for item in [profile['versionFile'],*profile['lockFiles']]:
        read(dest,item,16<<20)
    return dict(schema='product-check/v1',job=profile['sourceJob'],library=revision,
                profile_sha256=hashlib.sha256(read(dest,PROFILE)).hexdigest(),
                jenkinsfile_sha256=hashlib.sha256(read(dest,'Jenkinsfile')).hexdigest(),
                scope='candidate-files-only',dispatch_authority=False,release_authority=False)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('init','check'))
    parser.add_argument('--profile',type=Path,required=True)
    parser.add_argument('--library',required=True)
    parser.add_argument('--target',type=Path,required=True)
    args=parser.parse_args()
    os.umask(0o077)
    revision=library(args.library)
    target=args.target.absolute()
    source=args.profile.absolute()
    require(not source.is_relative_to(target),'independent profile')
    p=validate(parse(read(source.parent,source.name)))
    if args.action=='init':
        initialize(target,render(p,revision))
        result=dict(scope='starter-only',job=p['sourceJob'],dispatch_authority=False,release_authority=False)
    else:
        result=check(target,p,revision)
    print(json.dumps(result,sort_keys=True))


if __name__=='__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
