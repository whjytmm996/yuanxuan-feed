#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""源选实时目录刷新器（GitHub Actions，每 6 小时；也能在本地用个人 token 跑）。

做什么
  1) 已有收录（state/static.json）：GraphQL 批量刷新 stars / forks / pushedAt；
     只有 pushedAt 变化的仓库才去查最新 Release（省 GraphQL 配额），从 Release 资产 digest 直接拿 sha256。
  2) 新发现：GitHub Search 搜最近推送 / 最近创建 / 中文安卓 / android-app 主题仓库，
     有「最新 Release 带 APK」且过了敏感词护栏、去重后加入目录（首轮最多新增 MAX_NEW_PER_RUN 个）。
  3) 周增：state/stars.json 每天一份快照，≥6 天基线做 7 天差分；新建 ≤10 天的仓库直接用总 Star。
  4) 合并出 build/catalog.json，调用 feed_publish.py 生成签名目录（catalog/*.json）。

环境变量
  GITHUB_TOKEN / GH_TOKEN   GitHub token（Actions 自带；本地用 gh hosts.yml 里那个）
  YX_SIGN_KEY_PATH          RSA 私钥 PEM 路径（默认 /tmp/yx_sign_priv.pem）

本地用法：GH_TOKEN=... YX_SIGN_KEY_PATH=keystore/live-signing-private.pem python3 pipeline/feed_refresh.py [--limit-new N] [--no-publish]
"""
import argparse
import concurrent.futures as cf
import datetime
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import catalog_guard  # noqa: E402
import feed_publish  # noqa: E402
import feed_live  # noqa: E402

STATE = os.path.join(ROOT, 'state')
BUILD = os.path.join(ROOT, 'build')
API = 'https://api.github.com'
TZ = datetime.timezone(datetime.timedelta(hours=8))
NOW = datetime.datetime.now(TZ)
TODAY = NOW.date()
TODAY_S = TODAY.isoformat()
MAX_NEW_PER_RUN = 6
MAX_TOTAL = 2500
HISTORY_DAYS = 21
UA = 'yuanxuan-feed-refresh/1.0'

CATS = [
    ('privacy', '隐私安全', '代理、密码与防护', ['vpn', 'proxy', 'privacy', 'password', '2fa', 'totp', 'authenticator', 'firewall',
        'ad-block', 'adblock', 'wireguard', 'shadowsocks', 'v2ray', 'xray', 'trojan', 'dns', 'pcap', 'packet', 'security',
        'encryption', 'encrypted', 'vault', 'keepass', 'otp', '代理', '隐私', '密码', '加密', '去广告', '广告拦截', '验证器']),
    ('media', '影音', '播放器、音乐与下载', ['music', 'video', 'player', 'youtube', 'bilibili', 'anime', 'podcast', 'stream', 'dlna',
        'iptv', 'mpv', 'media', 'audio', 'sound', 'lyrics', 'radio', 'tv', '影视', '音乐', '播放器', '视频', '下载器', 'yt-dlp', 'mp3']),
    ('reading', '阅读', 'RSS、漫画与电子书', ['rss', 'reader', 'ebook', 'e-book', 'epub', 'book', 'comic', 'manga', 'novel', 'news',
        'dictionary', 'feed', 'kindle', '阅读', '小说', '漫画', '电子书', '词典', '资讯']),
    ('chat', '社交通讯', '聊天、邮件与短信', ['messenger', 'chat', 'telegram', 'matrix', 'signal', 'mastodon', 'reddit', 'sms', 'email',
        'mail', 'podcast client', 'social', 'forum', 'discord', 'irc', 'ntfy', 'push', '转发', '短信', '邮件', '聊天', '社交', '通讯']),
    ('work', '效率办公', '笔记、文档与工具', ['note', 'notes', 'todo', 'task', 'markdown', 'office', 'pdf', 'document', 'scanner', 'scan',
        'ocr', 'translate', 'translation', 'translator', 'calculator', 'clipboard', 'habit', 'calendar', 'planner', 'reminder',
        'memo', 'diary', 'journal', 'password manager', 'productivity', 'flashcard', '笔记', '待办', '文档', '扫描', '翻译', '计算器', '日记']),
    ('games', '游戏与模拟', '模拟器与独立游戏', ['game', 'gaming', 'emulator', 'puzzle', 'sudoku', 'roguelike', 'minecraft', 'psp', 'nintendo', 'retro',
        'arcade', 'chess', 'card game', '游戏', '模拟器', '汉化']),
    ('dev', '开发工具', '终端、Git 与调试', ['terminal', 'termux', 'shell', 'ssh', 'git client', 'git', 'code editor', 'editor', 'ide', 'developer',
        'debug', 'adb', 'root', 'shizuku', 'magisk', 'kernelsu', 'frida', 'docker', 'linux', '终端', '开发', '脚本', '编辑器', 'root',
        'llm', 'ai-agent', 'ai agent', 'claude', 'codex', 'deepseek', 'openai', 'chatgpt', 'copilot', 'coding agent', 'coding-agent', 'prompt', 'mcp', 'ai 编程', '编程助手']),
    ('system', '系统', '桌面、相册与文件', ['launcher', 'file manager', 'file explorer', 'files', 'gallery', 'photo', 'camera', 'keyboard', 'ime',
        'backup', 'debloat', 'installer', 'package manager', 'apk', 'manager', 'wallpaper', 'icon pack', 'battery', 'cleaner',
        'uninstall', 'app manager', 'system', '桌面', '文件管理', '相册', '相机', '键盘', '安装器', '管理', '系统']),
    ('life', '生活', '健康、出行与日常', ['fitness', 'gym', 'workout', 'weather', 'map', 'osm', 'openstreetmap', 'compass', 'health', 'diet',
        'habit', 'finance', 'budget', 'expense', 'recipe', 'cook', 'sport', 'run', 'step', 'meditation', 'sleep', '天气', '地图', '健康', '健身', '记账']),
    ('tools', '工具', '实用小工具与效率助手', ['browser', 'tool', 'utility', 'util', 'converter', 'toolbox', '工具箱', '工具']),
]
CAT_KEYS = {c[0]: c for c in CATS}
CAT_DEFS = [('media', '影音', '播放器、音乐与下载'), ('tools', '工具', '实用小工具与效率助手'), ('privacy', '隐私安全', '代理、密码与防护'),
            ('reading', '阅读', 'RSS、漫画与电子书'), ('system', '系统', '桌面、相册与文件'), ('life', '生活', '健康、出行与日常'),
            ('work', '效率办公', '笔记、文档与翻译'), ('chat', '社交通讯', '聊天、邮件与短信'), ('games', '游戏与模拟', '模拟器与独立游戏'),
            ('dev', '开发工具', '终端、Git 与调试')]
FLOATING_TAGS = {'nightly', 'latest', 'beta', 'alpha', 'dev', 'ci', 'debug', 'canary', 'snapshot', 'daily', 'rolling', 'master', 'main'}


# ------------------------------------------------------------------ HTTP
def get_token():
    t = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN') or ''
    if t:
        return t
    try:
        cfg = open(os.path.expanduser('~/.config/gh/hosts.yml')).read()
        m = re.search(r'oauth_token:\s*(\S+)', cfg)
        if m:
            return m.group(1)
    except Exception:
        pass
    return ''


TOKEN = get_token()


def http_json(url, data=None, method='GET', timeout=45):
    headers = {'User-Agent': UA, 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'}
    if TOKEN:
        headers['Authorization'] = 'Bearer ' + TOKEN
    body = None
    if data is not None:
        body = json.dumps(data).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, data=body, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            last = e
            txt = ''
            try:
                txt = e.read().decode('utf-8', 'replace')[:200]
            except Exception:
                pass
            if e.code in (403, 429) and attempt < 2:
                time.sleep(8 * (attempt + 1))
                continue
            if e.code >= 500 and attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            raise RuntimeError('HTTP %s %s: %s' % (e.code, url.split('?')[0], txt))
        except Exception as e:  # 网络抖动
            last = e
            if attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            raise
    raise RuntimeError('http failed: %s' % last)


def gql(query, variables):
    res = http_json(API + '/graphql', {'query': query, 'variables': variables}, method='POST', timeout=60)
    if res.get('errors'):
        msgs = '; '.join(str(x.get('message'))[:160] for x in res['errors'][:3])
        raise RuntimeError('graphql: ' + msgs)
    return res.get('data') or {}


# ------------------------------------------------------------------ 字段工具
def fmt_size(n):
    n = int(n or 0)
    if n >= 1 << 30:
        return '%.2f GB' % (n / (1 << 30))
    if n >= 1 << 20:
        return ('%d MB' if n >= 10 << 20 else '%.1f MB') % (n / (1 << 20))
    return '%d KB' % (n / 1024)


def date10(s):
    return (s or '')[:10]


def tag_display(tag):
    t = (tag or '').strip()
    if not t:
        return ''
    if re.match(r'^v\d', t, re.I):
        return 'v' + t[1:]
    if re.match(r'^\d', t):
        return 'v' + t
    return t


def is_floating(tag):
    t = (tag or '').strip()
    return (t.lower() in FLOATING_TAGS) or (not re.search(r'\d', t))


def abi_of(name):
    n = (name or '').lower()
    if 'arm64' in n or 'aarch64' in n:
        return 'arm64-v8a'
    if 'armeabi' in n or 'arm32' in n or 'arm-v7' in n or 'armv7' in n:
        return 'armeabi-v7a'
    if 'x86_64' in n or 'x64' in n:
        return 'x86_64'
    if 'x86' in n:
        return 'x86'
    if 'universal' in n or 'all' in n or 'fat' in n:
        return '通用'
    return 'APK'


def apk_score(a):
    n = (a.get('name') or '').lower()
    s = 0
    if 'arm64' in n or 'aarch64' in n:
        s += 50
    if 'armeabi' in n or 'arm32' in n or 'arm-v7' in n or 'armv7' in n:
        s += 30
    if 'universal' in n or 'all' in n or 'fat' in n:
        s += 25
    if 'x86' in n or 'x64' in n or 'amd64' in n:
        s -= 25
    if 'tv' in n:
        s -= 8
    if 'debug' in n:
        s -= 40
    if a.get('sha256'):
        s += 6
    if a.get('size'):
        s += 2
    return s


def pretty_name(raw):
    n = (raw or '').strip()
    if not n:
        return n
    base = re.sub(r'[-_.](android|android[-_]?app|app|client)$', '', n, flags=re.I).strip('-_ .')
    if len(base) < 2:
        base = n
    if re.search(r'[a-z][A-Z]', base) or re.search(r'[a-z]-[A-Z][a-z]', base):
        return base[:40]
    words = [w for w in re.split(r'[-_\s]+', base) if w]
    out = []
    for w in words:
        if w.isupper() and len(w) <= 4:
            out.append(w)
        elif w.islower():
            out.append(w[:1].upper() + w[1:])
        else:
            out.append(w)
    return ' '.join(out)[:40] or n


def categorize(name, desc, topics):
    text = ' '.join([name or '', desc or '', ' '.join(topics or [])]).lower()
    best, best_score = 'tools', 0
    for key, _n, _sub, kws in CATS:
        sc = 0
        for kw in kws:
            if kw in text:
                w = 2.2 if len(kw) >= 4 else 1.4
                if kw in (name or '').lower():
                    w += 1.5
                if kw in ' '.join(topics or []).lower():
                    w += 1.2
                sc += w
        if sc > best_score:
            best, best_score = key, sc
    return best


def split_repo(full):
    if not full or '/' not in full:
        return None, None
    o, n = full.split('/', 1)
    return o.strip(), n.strip()


# ------------------------------------------------------------------ GraphQL
META_FIELDS = '''
  nameWithOwner stargazerCount forkCount pushedAt createdAt isArchived
  primaryLanguage { name } licenseInfo { spdxId }
'''


def gql_meta(repos, batch=40):
    """repos: [(owner,name)] -> {(owner/name).lower(): node}"""
    out = {}
    for i in range(0, len(repos), batch):
        chunk = repos[i:i + batch]
        v, parts = {}, []
        for j, (o, n) in enumerate(chunk):
            v['o%d' % j] = o
            v['n%d' % j] = n
            parts.append('r%d: repository(owner:$o%d, name:$n%d) { %s }' % (j, j, j, META_FIELDS))
        q = 'query(' + ','.join('$o%d:String!,$n%d:String!' % (j, j) for j in range(len(chunk))) + '){ ' + ' '.join(parts) + ' }'
        try:
            data = gql(q, v)
        except Exception as e:
            print('[meta] batch fail %s..: %s' % (chunk[0], str(e)[:140]), flush=True)
            continue
        for j, (o, n) in enumerate(chunk):
            out[(o + '/' + n).lower()] = data.get('r%d' % j)
        if i and i % 400 == 0:
            print('[meta] %d/%d' % (i, len(repos)), flush=True)
    return out


REL_FIELDS = '''
  releases(last: 3, orderBy: {field: CREATED_AT, direction: DESC}) {
    nodes {
      tagName publishedAt isPrerelease description
      releaseAssets(first: 20) { nodes { name size downloadUrl contentType digest } }
    }
  }
'''


def gql_releases(repos, batch=12):
    """repos: [(owner,name)] -> {(owner/name).lower(): [release_node,...]}"""
    out = {}
    for i in range(0, len(repos), batch):
        chunk = repos[i:i + batch]
        v, parts = {}, []
        for j, (o, n) in enumerate(chunk):
            v['o%d' % j] = o
            v['n%d' % j] = n
            parts.append('r%d: repository(owner:$o%d, name:$n%d) { %s }' % (j, j, j, REL_FIELDS))
        q = 'query(' + ','.join('$o%d:String!,$n%d:String!' % (j, j) for j in range(len(chunk))) + '){ ' + ' '.join(parts) + ' }'
        try:
            data = gql(q, v)
        except Exception as e:
            print('[rel] batch fail %s..: %s' % (chunk[0], str(e)[:140]), flush=True)
            continue
        for j, (o, n) in enumerate(chunk):
            node = data.get('r%d' % j) or {}
            out[(o + '/' + n).lower()] = ((node.get('releases') or {}).get('nodes')) or []
    return out


def release_from_nodes(nodes):
    """从 GraphQL releases nodes（新→旧）里挑第一个含 APK 资产的 Release，转成目录 release 结构。"""
    if not nodes:
        return None
    hist = []
    for nd in nodes:
        tag = nd.get('tagName') or ''
        if tag and len(hist) < 5:
            h = {'tag': tag, 'tagDisplay': tag_display(tag), 'publishedAt': date10(nd.get('publishedAt'))}
            if not any(x['tag'] == tag for x in hist):
                hist.append(h)
    for nd in nodes:
        assets = ((nd.get('releaseAssets') or {}).get('nodes')) or []
        apks = []
        for a in assets:
            nm = a.get('name') or ''
            dl = a.get('downloadUrl') or ''
            if not nm.lower().endswith('.apk') or not dl.startswith('https://github.com/'):
                continue
            if int(a.get('size') or 0) <= 0:
                continue
            dg = (a.get('digest') or '').lower()
            sha = dg.split(':', 1)[1] if dg.startswith('sha256:') else ''
            apks.append({'name': nm, 'url': dl, 'size': int(a.get('size') or 0), 'sha256': sha})
        if not apks:
            continue
        ranked = sorted(apks, key=lambda x: (-apk_score(x), len(x['name'])))
        good, seen = [], set()
        for a in ranked:
            n = a['name'].lower()
            if n in seen:
                continue
            if 'debug' in n or 'x86' in n or 'x64' in n or 'amd64' in n:
                continue
            seen.add(n)
            good.append(a)
        if not good:
            good = ranked
        picked = good[:4]
        # 多架构资产展示标签
        apks_out, seen_lab = [], {}
        for a in picked:
            ln = a['name'].lower()
            abi = abi_of(a['name'])
            var = ''
            for kw, lab in (('fdroid', 'F-Droid'), ('googleplay', 'Play 版'), ('github', 'GitHub'), ('nightly', 'Nightly'), ('beta', 'Beta'),
                            ('alpha', 'Alpha'), ('universal', '通用'), ('release', ''), ('signed', '')):
                if kw in ln:
                    var = lab
                    break
            label = ('通用 · ' + abi) if (var == '通用' and abi != '通用') else (abi + (' · ' + var if var and var not in abi else ''))
            seen_lab[label] = seen_lab.get(label, 0) + 1
            if seen_lab[label] > 1:
                label += ' #' + str(seen_lab[label])
            apks_out.append({'name': a['name'], 'url': a['url'], 'size': a['size'], 'sizeText': fmt_size(a['size']),
                             'sha256': a['sha256'], 'abi': abi, 'label': label})
        main = good[0]
        tag = nd.get('tagName') or ''
        ver = re.sub(r'^v(?=\d)', '', tag)
        notes = (nd.get('description') or '').strip()
        return {
            'tag': tag, 'tagDisplay': tag_display(tag), 'versionName': ver, 'versionCode': '',
            'minSdk': 0, 'targetSdk': 0,
            'size': main['size'], 'sizeText': fmt_size(main['size']),
            'apkName': main['name'], 'apkUrl': main['url'], 'sha256': main['sha256'],
            'apks': apks_out, 'history': [h for h in hist if h['tag'] != tag],
            'package': '', 'signerDn': '', 'signerSha256': '', 'schemes': [], 'abi': [],
            'apkCount': len(apks), 'publishedAt': date10(nd.get('publishedAt')), 'notes': notes[:1400],
            'floating': bool(is_floating(tag) or nd.get('isPrerelease')), 'linkChecked': True,
        }
    return None


# ------------------------------------------------------------------ 发现
def discovery_queries():
    d10 = (TODAY - datetime.timedelta(days=10)).isoformat()
    d14 = (TODAY - datetime.timedelta(days=14)).isoformat()
    d60 = (TODAY - datetime.timedelta(days=60)).isoformat()
    d120 = (TODAY - datetime.timedelta(days=120)).isoformat()
    return [
        ('topic:android-app created:>=%s stars:>=10 archived:false fork:false' % d60, 'stars', 40),
        ('topic:android-application created:>=%s stars:>=8 archived:false fork:false' % d60, 'stars', 30),
        ('topic:android-app stars:>=30 pushed:>=%s archived:false fork:false' % d14, 'stars', 50),
        ('topic:android stars:>=80 pushed:>=%s archived:false fork:false' % d10, 'stars', 50),
        ('"android app" in:description stars:>=40 pushed:>=%s archived:false fork:false' % d14, 'stars', 30),
        ('"安卓" in:description stars:>=20 pushed:>=%s archived:false fork:false' % d14, 'stars', 30),
        ('topic:android-app created:>=%s stars:>=30 archived:false fork:false' % d120, 'stars', 30),
        ('topic:android-client stars:>=20 created:>=%s archived:false fork:false' % d120, 'stars', 25),
    ]


def search_repos():
    out, seen = [], set()
    for q, sort, per in discovery_queries():
        url = API + '/search/repositories?' + urllib.parse.urlencode({'q': q, 'sort': sort, 'order': 'desc', 'per_page': per})
        try:
            d = http_json(url, timeout=40)
        except Exception as e:
            print('[search] fail: %s -> %s' % (q[:60], str(e)[:120]), flush=True)
            continue
        for r in d.get('items') or []:
            fn = (r.get('full_name') or '').lower()
            if not fn or fn in seen or r.get('archived') or r.get('fork'):
                continue
            seen.add(fn)
            out.append(r)
        time.sleep(0.4)
    return out


# ------------------------------------------------------------------ 周增
def parse_date(s):
    try:
        return datetime.date.fromisoformat(s)
    except Exception:
        return None


def weekly_delta(aid, stars_now, created, hist, old):
    """hist: {date_iso: {id: stars}}（不含今天）。返回 dict：
      weeklyDelta 真实周增（span 6..11 天）或按日均折算的估算周增（span 2..5 天，deltaEst=True）
      deltaDays   实际快照跨度天数
      deltaRaw    实际快照差分
      deltaEst    是否折算值
    规则：优先选 6..11 天里跨度最小的快照（真实周增）；否则选 2..5 天里跨度最大的快照按 7 天折算；
    不再把新建仓库的总 Star 当作周增（避免新库污染周榜）。
    """
    old = old or {}
    cands = []
    for d, m in hist.items():
        if aid not in m:
            continue
        dd = parse_date(d)
        if not dd:
            continue
        span = (TODAY - dd).days
        if 2 <= span <= 11:
            cands.append((span, d, int(m[aid])))
    actual = [c for c in cands if c[0] >= 6]
    if actual:
        span, d, old_stars = min(actual)
        delta = int(stars_now) - old_stars
        if delta >= 0:
            return {'weeklyDelta': delta, 'deltaDays': span, 'deltaRaw': delta, 'deltaEst': False}
    est = [c for c in cands if c[0] <= 5]
    if est:
        span, d, old_stars = max(est)
        delta = int(stars_now) - old_stars
        if delta >= 0:
            return {'weeklyDelta': int(round(delta * 7.0 / span)), 'deltaDays': span, 'deltaRaw': delta, 'deltaEst': True}
    return {'weeklyDelta': old.get('weeklyDelta'), 'deltaDays': old.get('deltaDays') or 0,
            'deltaRaw': old.get('deltaRaw'), 'deltaEst': bool(old.get('deltaEst'))}


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit-new', type=int, default=MAX_NEW_PER_RUN)
    ap.add_argument('--no-publish', action='store_true')
    args = ap.parse_args()
    t0 = time.time()
    static = json.load(open(os.path.join(STATE, 'static.json'), encoding='utf-8'))
    releases = json.load(open(os.path.join(STATE, 'releases.json'), encoding='utf-8'))
    live = json.load(open(os.path.join(STATE, 'live.json'), encoding='utf-8'))
    starhist = json.load(open(os.path.join(STATE, 'stars.json'), encoding='utf-8'))
    s_apps = static['apps']
    l_apps = live['apps']
    repo_to_id = {}
    for aid, a in s_apps.items():
        repo_to_id[(a.get('repo') or '').lower()] = aid
    meta0 = live.get('meta') or {}
    run_no = int(meta0.get('runNo') or 0) + 1
    new_ids, touched_release, pushed_changed = [], [], 0

    # 1) 刷新已有仓库的 stars / forks / pushedAt
    all_repos = []
    for aid, a in s_apps.items():
        o, n = split_repo(a.get('repo'))
        if o and n:
            all_repos.append((o, n))
    print('[refresh] existing repos=%d token=%s' % (len(all_repos), 'yes' if TOKEN else 'NO'), flush=True)
    metas = gql_meta(all_repos)
    need_rel = []
    for aid, a in s_apps.items():
        key = (a.get('repo') or '').lower()
        g = metas.get(key)
        l = l_apps.setdefault(aid, {})
        if g:
            l['stars'] = int(g.get('stargazerCount') or 0)
            l['forks'] = int(g.get('forkCount') or 0)
            l['updated'] = date10(g.get('pushedAt'))
            l['pushedAt'] = g.get('pushedAt') or l.get('pushedAt') or ''
            if g.get('createdAt'):
                a['created'] = date10(g.get('createdAt'))
            if (g.get('primaryLanguage') or {}).get('name'):
                a['lang'] = g['primaryLanguage']['name']
            lic = ((g.get('licenseInfo') or {}).get('spdxId')) or ''
            if lic and lic != 'NOASSERTION':
                a['license'] = lic
            l['archived'] = bool(g.get('isArchived'))
        if not l.get('pushedAt'):
            l['pushedAt'] = ''
        if l['pushedAt'] != l.get('_pushedAt'):
            need_rel.append((aid, a.get('repo')))
    # 只查「没查过 pushedAt」或「pushedAt 变了」或「还没有 release」的仓库
    real_need = []
    for aid, repo in need_rel:
        l = l_apps.get(aid) or {}
        rel = releases.get(aid) or {}
        if not rel.get('tag') or l.get('pushedAt') != l.get('_pushedAt'):
            real_need.append((aid, repo))
    print('[refresh] releases to check=%d' % len(real_need), flush=True)
    if real_need:
        pairs = []
        for aid, repo in real_need:
            o, n = split_repo(repo)
            if o and n:
                pairs.append((o, n))
        rel_map = gql_releases(pairs)
        for aid, repo in real_need:
            l = l_apps.setdefault(aid, {})
            l['_pushedAt'] = l.get('pushedAt') or ''
            nodes = rel_map.get((repo or '').lower())
            if not nodes:
                continue
            rel = release_from_nodes(nodes)
            if rel and rel.get('tag') and rel['tag'] != (releases.get(aid) or {}).get('tag'):
                releases[aid] = rel
                touched_release.append(aid)

    # 2) 发现新仓库
    if len(s_apps) < MAX_TOTAL and args.limit_new > 0:
        found = search_repos()
        NON_APP_RE = re.compile(
            r'\b(framework|sdk|library|template|boilerplate|starter|cheatsheet|cheat sheet|awesome|tutorial|course|'
            r'documentation|docs|example|examples|sample|plugin|vscode|extension|starter kit|curated list|reading list)\b', re.I)
        cands = []
        for r in found:
            fn = (r.get('full_name') or '').lower()
            if fn in repo_to_id:
                continue
            desc = r.get('description') or ''
            nm = r.get('name') or ''
            why = catalog_guard.sensitive_reason({'id': fn, 'repo': fn, 'name': nm, 'tagline': desc, 'desc': desc})
            if why:
                continue
            if NON_APP_RE.search(nm + ' ' + desc):
                continue
            if int(r.get('stargazers_count') or 0) < 50:
                continue
            topics_l = [str(t).lower() for t in (r.get('topics') or [])]
            if 'android-library' in topics_l or 'library' in topics_l:
                continue
            cands.append(r)
        # 按 Star 排，但把所有候选都查一遍 Release（只有真带 APK 的才算应用，框架/库自然被筛掉）
        cands.sort(key=lambda r: -(r.get('stargazers_count') or 0))
        cands = cands[:200]
        pairs, rmap = [], {}
        for r in cands:
            o, n = split_repo(r.get('full_name'))
            if o and n:
                pairs.append((o, n))
                rmap[(o + '/' + n).lower()] = r
        meta_new = gql_meta(pairs)
        rel_new = gql_releases(pairs)
        used_ids = set(s_apps.keys())

        def make_id(full):
            base = re.sub(r'[^a-z0-9]+', '-', full.lower()).strip('-')
            if len(base) > 40:
                base = base[:34].rstrip('-') + '-' + format(__import__('zlib').crc32(full.encode()) & 0xffffffff, 'x')[:5]
            cand = base
            i = 2
            while cand in used_ids or len(cand) > 48:
                cand = base[:40] + '-' + format(__import__('zlib').crc32((full + str(i)).encode()) & 0xffffffff, 'x')[:5]
                i += 1
            used_ids.add(cand)
            return cand

        # 先找齐「Release 带 APK」的候选，再按 Star 取前 limit_new 个入目录
        accepted = []
        for key, r in rmap.items():
            g = meta_new.get(key) or {}
            nodes = rel_new.get(key) or []
            rel = release_from_nodes(nodes)
            if not (rel and g and not g.get('isArchived')):
                continue
            # 新发现只收正式安装包：example / sample / debug / demo / template 一律不要
            if re.search(r'(example|sample|debug|demo|template|unittest|test)', (rel.get('apkName') or ''), re.I):
                continue
            accepted.append((r, g, rel))
        accepted.sort(key=lambda x: -(x[0].get('stargazers_count') or 0))
        added = 0
        for r, g, rel in accepted:
            if added >= args.limit_new:
                break
            owner, rname = split_repo(r.get('full_name'))
            full = owner + '/' + rname
            key = full.lower()
            desc = (r.get('description') or '').strip()
            topics = (r.get('topics') or [])[:8]
            cat_key = categorize(rname, desc, topics)
            c = CAT_KEYS[cat_key]
            name = pretty_name(rname)
            aid = make_id(full)
            s_apps[aid] = {
                'id': aid, 'repo': full, 'owner': owner, 'name': name, 'repoName': rname,
                'tagline': (desc[:70] if desc else (name + ' · GitHub 开源 Android 应用')),
                'desc': desc, 'hl': [], 'category': c[1], 'categoryKey': cat_key, 'editorPick': False, 'tier': 'community',
                'icon': '', 'shots': [], 'cover': '',
                'lang': (g.get('primaryLanguage') or {}).get('name') or '',
                'license': ((g.get('licenseInfo') or {}).get('spdxId') or '') if ((g.get('licenseInfo') or {}).get('spdxId') != 'NOASSERTION') else '',
                'created': date10(r.get('created_at') or g.get('createdAt')), 'homepage': r.get('homepage') or '',
                'topics': topics, 'security': None, 'readmeHtml': '',
            }
            releases[aid] = rel
            l_apps[aid] = {
                'stars': int(g.get('stargazerCount') or r.get('stargazers_count') or 0),
                'forks': int(g.get('forkCount') or r.get('forks_count') or 0),
                'updated': date10(g.get('pushedAt') or r.get('pushed_at')),
                'pushedAt': g.get('pushedAt') or r.get('pushed_at') or '',
                '_pushedAt': g.get('pushedAt') or r.get('pushed_at') or '',
                'weeklyDelta': None, 'deltaDays': 0, 'deltaRaw': None, 'deltaEst': False,
                'firstSeen': TODAY_S, 'archived': False,
            }
            repo_to_id[key] = aid
            new_ids.append(aid)
            added += 1
        print('[discover] candidates=%d accepted=%d new_apps=%d %s' % (
            len(cands), len(accepted), len(new_ids), [s_apps[i]['repo'] for i in new_ids]), flush=True)

    # 3) 周增 + 今日快照
    for aid, a in s_apps.items():
        l = l_apps.setdefault(aid, {})
        upd = weekly_delta(aid, l.get('stars') or 0, a.get('created'), starhist, l)
        l['weeklyDelta'] = upd['weeklyDelta']
        l['deltaDays'] = upd['deltaDays']
        l['deltaRaw'] = upd['deltaRaw']
        l['deltaEst'] = upd['deltaEst']
        if not l.get('firstSeen'):
            l['firstSeen'] = ''
    today_snap = starhist.setdefault(TODAY_S, {})
    for aid, l in l_apps.items():
        if aid in s_apps:
            today_snap[aid] = int(l.get('stars') or 0)
    for d in list(starhist.keys()):
        dd = parse_date(d)
        if dd and (TODAY - dd).days > HISTORY_DAYS:
            del starhist[d]

    # 4) 合并 catalog
    apps = []
    for aid, s in s_apps.items():
        l = l_apps.get(aid) or {}
        a = dict(s)
        for k in ('stars', 'forks', 'updated', 'weeklyDelta', 'deltaDays', 'deltaRaw', 'deltaEst', 'firstSeen'):
            if k in l and l[k] is not None:
                a[k] = l[k]
        if 'deltaEst' not in a:
            a['deltaEst'] = False
        a['release'] = releases.get(aid) or {}
        a['rankTotal'] = 0
        apps.append(a)
    # 兼容老字段
    for a in apps:
        a.pop('pushedAt', None)
        a.pop('archived', None)
    apps.sort(key=lambda x: -(x.get('stars') or 0))
    for i, a in enumerate(apps):
        a['rankTotal'] = i + 1
    cnt = {}
    for a in apps:
        cnt[a.get('categoryKey') or 'tools'] = cnt.get(a.get('categoryKey') or 'tools', 0) + 1
    categories = [{'key': k, 'name': n, 'sub': s, 'count': cnt.get(k, 0)} for k, n, s in CAT_DEFS if cnt.get(k, 0) > 0]
    start = TODAY - datetime.timedelta(days=6)
    com = [a for a in apps if a.get('tier') != 'curated']
    oldest = min(starhist.keys()) if starhist else ''
    stats = {
        'total': len(apps), 'curated': len(apps) - len(com), 'community': len(com),
        'withWeekly': sum(1 for a in apps if a.get('weeklyDelta') is not None),
        'withWeeklyEst': sum(1 for a in apps if a.get('weeklyDelta') is not None and a.get('deltaEst')),
        'weeklyMethod': 'GitHub 星标日快照差分（7 天窗口；不足 6 天时按日均折算并标注）',
        'withFingerprint': sum(1 for a in com if (a.get('release') or {}).get('sha256')),
        'withNotes': sum(1 for a in com if (a.get('release') or {}).get('notes')),
        'withReadme': sum(1 for a in com if a.get('readmeHtml')),
        'withHistory': sum(1 for a in com if (a.get('release') or {}).get('history')),
        'withMultiAsset': sum(1 for a in com if len((a.get('release') or {}).get('apks') or []) > 1),
        'withFloating': sum(1 for a in com if (a.get('release') or {}).get('floating')),
        'withLinkChecked': sum(1 for a in com if (a.get('release') or {}).get('linkChecked')),
        'recent365': sum(1 for a in apps if a.get('created') and a['created'] >= (TODAY - datetime.timedelta(days=365)).isoformat()),
        'deltaSnapshot': oldest,
        'sensitiveFiltered': 0,
    }
    catalog = {
        'schema': 2, 'generatedAt': NOW.isoformat(timespec='seconds'), 'today': TODAY_S,
        'dailySeed': int(TODAY.strftime('%Y%m%d')),
        'week': {'start': start.isoformat(), 'end': TODAY_S, 'label': '%02d.%02d – %02d.%02d' % (start.month, start.day, TODAY.month, TODAY.day)},
        'stats': stats, 'categories': categories, 'apps': apps,
    }
    catalog = catalog_guard.apply_guard(catalog, verbose=True)
    # 被护栏剔除的条目同步移出 state，避免每轮重复进来
    kept = {a['id'] for a in catalog['apps']}
    for aid in [x for x in list(s_apps.keys()) if x not in kept]:
        s_apps.pop(aid, None)
        releases.pop(aid, None)
        l_apps.pop(aid, None)

    # 5) 写 state / build
    live['apps'] = l_apps
    live['meta'] = {'lastRun': NOW.isoformat(timespec='seconds'), 'runNo': run_no,
                    'lastSummary': {'new': len(new_ids), 'newRepos': [s_apps[i]['repo'] for i in new_ids if i in s_apps],
                                    'releasesUpdated': len(touched_release), 'total': len(s_apps)}}
    os.makedirs(BUILD, exist_ok=True)
    def dump(path, obj):
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))
    dump(os.path.join(STATE, 'static.json'), static)
    dump(os.path.join(STATE, 'releases.json'), releases)
    dump(os.path.join(STATE, 'live.json'), live)
    dump(os.path.join(STATE, 'stars.json'), starhist)
    dump(os.path.join(BUILD, 'catalog.json'), catalog)

    # 6) 签名发布
    if not args.no_publish:
        feed_publish.main()
        feed_live.main()

    print('[done] run=%d apps=%d (curated %d) new=%d releasesUpdated=%d weekly=%d days=%s in %.1fs' % (
        run_no, len(catalog['apps']), stats['curated'], len(new_ids), len(touched_release), stats['withWeekly'],
        sorted(starhist.keys())[-3:], time.time() - t0), flush=True)


if __name__ == '__main__':
    main()
