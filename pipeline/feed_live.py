#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 state 生成签名 live.json（严选 55 款的实时 Star / 周增 / 最新 tag 叠加层）。

输出到仓库根 live.json（RS256 信封，keyId 与目录相同）。字段与 App 端 applyLivePayload 对齐：
  items[id] = [stars, weeklyDelta, latestTag]
每次刷新 generatedAt 都会变，所以 live.json 每轮都会更新；App 端 LiveUpdater 验签后热应用。
"""
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import feed_publish  # noqa: E402

ROOT = os.getcwd()
STATE = os.path.join(ROOT, 'state')


def main():
    static = json.load(open(os.path.join(STATE, 'static.json'), encoding='utf-8'))['apps']
    live = json.load(open(os.path.join(STATE, 'live.json'), encoding='utf-8'))
    rels = json.load(open(os.path.join(STATE, 'releases.json'), encoding='utf-8'))
    now = live['meta']['lastRun']
    today = datetime.date.fromisoformat(now[:10])
    start = today - datetime.timedelta(days=6)
    items = {}
    for aid, a in static.items():
        if a.get('tier') != 'curated':
            continue
        l = live['apps'].get(aid) or {}
        delta = l.get('weeklyDelta')
        tag = (rels.get(aid) or {}).get('tag') or ''
        items[aid] = [int(l.get('stars') or a.get('stars') or 0),
                      int(delta) if isinstance(delta, (int, float)) else None, tag]
    payload = {
        'v': 1, 'generatedAt': now, 'today': today.isoformat(),
        'week': {'start': start.isoformat(), 'end': today.isoformat(),
                 'label': '%02d.%02d – %02d.%02d' % (start.month, start.day, today.month, today.day)},
        'windowDays': 7,
        'method': 'GitHub 星标快照 7 天差分（每 6 小时自动刷新）· 严选条目实时叠加',
        'items': items,
    }
    raw, env = feed_publish.sign_envelope(payload, now)
    changed = feed_publish.write_if_changed(os.path.join(ROOT, 'live.json'), env)
    print('[live] items=%d changed=%s' % (len(items), changed), flush=True)


if __name__ == '__main__':
    main()
