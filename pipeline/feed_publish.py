#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""签发远程目录（GitHub Actions 自动刷新用，是 build_remote_catalog.py 的 CI 版）。

输入 build/catalog.json（由 feed_refresh.py 合并生成），输出：
  catalog/manifest.json  catalog/index.json  catalog/d00..d11.json
全部为 RS256 签名信封（私钥路径取环境变量 YX_SIGN_KEY_PATH，默认 /tmp/yx_sign_priv.pem）。
签名是确定性 PKCS#1 v1.5：payload 不变 → 输出字节不变，CI 里 git 只提交真正变化的文件。
"""
import base64
import hashlib
import json
import os
import subprocess
import zlib

ROOT = os.getcwd()
SRC = os.path.join(ROOT, 'build', 'catalog.json')
OUT = os.path.join(ROOT, 'catalog')
PRIV = os.environ.get('YX_SIGN_KEY_PATH', '/tmp/yx_sign_priv.pem')
PUB = os.path.join(ROOT, 'keystore', 'live-signing-public.pem')
KEY_ID = 'yx-live-1'
BUCKETS = 12
REL_SUMMARY_KEYS = ['tag', 'tagDisplay', 'versionName', 'versionCode', 'publishedAt', 'floating', 'apkCount', 'sizeText', 'package']


def jdump(o):
    return json.dumps(o, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def sign_envelope(payload_obj, issued_at):
    raw = jdump(payload_obj)
    p = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', PRIV], input=raw, capture_output=True)
    if p.returncode != 0:
        raise SystemExit('sign failed: ' + p.stderr.decode()[:300])
    sig = p.stdout
    env = {'alg': 'RS256', 'keyId': KEY_ID, 'issuedAt': issued_at, 'payload': raw.decode('utf-8'),
           'sig': base64.b64encode(sig).decode('ascii')}
    if os.path.exists(PUB):
        sig_path = '/tmp/_yx_ci_sig.bin'
        open(sig_path, 'wb').write(sig)
        v = subprocess.run(['openssl', 'dgst', '-sha256', '-verify', PUB, '-signature', sig_path], input=raw, capture_output=True)
        try:
            os.remove(sig_path)
        except OSError:
            pass
        if v.returncode != 0:
            raise SystemExit('self verify failed (public key mismatch?)')
    return raw, jdump(env)


def light_of(a, bucket):
    light = {k: v for k, v in a.items() if k not in ('release', 'security', 'readmeHtml')}
    rel = a.get('release') or {}
    light['rel'] = {k: rel[k] for k in REL_SUMMARY_KEYS if k in rel and rel[k] not in (None, '')}
    sec = a.get('security')
    if sec:
        light['sec'] = {'verdict': sec.get('verdict', 'pass'), 'warns': (sec.get('warns') or [])[:6]}
    light['_b'] = bucket
    return light


def write_if_changed(path, data):
    old = None
    if os.path.exists(path):
        with open(path, 'rb') as f:
            old = f.read()
    if old == data:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)
    return True


def main():
    cat = json.load(open(SRC, encoding='utf-8'))
    apps = cat['apps']
    os.makedirs(OUT, exist_ok=True)
    issued_at = cat.get('generatedAt') or ''
    if not issued_at:
        raise SystemExit('catalog.generatedAt missing')

    buckets = {i: {} for i in range(BUCKETS)}
    light_apps = []
    for a in apps:
        bid = zlib.crc32(a['id'].encode('utf-8')) % BUCKETS
        light_apps.append(light_of(a, bid))
        buckets[bid][a['id']] = {
            'release': a.get('release') or {},
            'security': a.get('security'),
            'readmeHtml': a.get('readmeHtml') or '',
        }

    index_obj = {'v': 2, 'generatedAt': issued_at, 'today': cat.get('today'), 'week': cat.get('week'),
                 'dailySeed': cat.get('dailySeed'), 'stats': cat.get('stats'), 'categories': cat.get('categories'),
                 'buckets': BUCKETS, 'apps': light_apps}
    index_raw, index_env = sign_envelope(index_obj, issued_at)
    changed = []
    if write_if_changed(os.path.join(OUT, 'index.json'), index_env):
        changed.append('catalog/index.json')

    shard_sha, shard_bytes = {}, {}
    for i in range(BUCKETS):
        key = 'd%02d' % i
        obj = {'v': 2, 'generatedAt': issued_at, 'bucket': key, 'apps': buckets[i]}
        raw, env = sign_envelope(obj, issued_at)
        if write_if_changed(os.path.join(OUT, key + '.json'), env):
            changed.append('catalog/%s.json' % key)
        shard_sha[key] = sha256(raw)
        shard_bytes[key] = len(raw)

    manifest_obj = {'v': 2, 'catalogVersion': issued_at, 'generatedAt': issued_at, 'today': cat.get('today'),
                    'count': len(apps), 'buckets': BUCKETS, 'shardKeys': ['d%02d' % i for i in range(BUCKETS)],
                    'indexSha256': sha256(index_raw), 'indexBytes': len(index_raw),
                    'shardSha256': shard_sha, 'shardBytes': shard_bytes,
                    'stats': {k: cat.get('stats', {}).get(k) for k in ('total', 'curated', 'community', 'withWeekly', 'withFingerprint')}}
    _, manifest_env = sign_envelope(manifest_obj, issued_at)
    if write_if_changed(os.path.join(OUT, 'manifest.json'), manifest_env):
        changed.append('catalog/manifest.json')

    print('[publish] apps=%d version=%s changed=%d files: %s' % (
        len(apps), issued_at, len(changed), ', '.join(c.split('/')[-1] for c in changed) or '(none)'))


if __name__ == '__main__':
    main()
