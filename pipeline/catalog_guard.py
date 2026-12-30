#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2.4.0 目录护栏：
1) 敏感/成人内容过滤（NSFW 正则，命中即从目录剔除，留审计清单）
2) 社区英文简介 → 中文摘要（规则词表机翻；翻不动的按「品类 + 语言」生成中性中文描述）
build_catalog.py 写出前调用 apply_guard()；也可单独执行本脚本对现有 data/catalog.json 生效。
"""
import re

# ---- 1) 敏感内容过滤 ---------------------------------------------------------
NSFW_RE = re.compile(
    r'(nhentai|nsfw|\bporn\b|porn|hentai|erotic|\bxxx\b|18\+|91porn|onlyfans|xvideos|pornhub|javbus|missav|'
    r'色情|成人视频|成人内容|成人小说|成人漫画|裸聊|约炮|看片神器|看黄|约炮神器|'
    r'ehviewer|e-hentai|exhentai|hanime|jmcomic|picacg|哔咔|禁漫)', re.I)
PIRATE_RE = re.compile(r'(破解版|破解会员|会员破解|付费破解|去广告破解|全网影视|盗版资源|盗版源|vip视频免费)', re.I)


def _blob(a):
    return ' '.join(str(a.get(k) or '') for k in ('id', 'repo', 'name', 'tagline', 'desc', 'repoName', 'taglineZh'))


def sensitive_reason(a):
    b = _blob(a)
    m = NSFW_RE.search(b)
    if m:
        return 'nsfw:' + m.group(1).lower()
    m = PIRATE_RE.search(b)
    if m:
        return 'pirate:' + m.group(1)
    return ''


# ---- 2) 英文简介 → 中文摘要（关键词标签式翻译：宁缺毋滥，不拼乱码） ------------
_CJK = re.compile(r'[\u4e00-\u9fff]')
_EMOJI = re.compile('[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]')

# 词类（按优先级，先命中先定）：(正则, 中文标签)
_HEAD = [
    (r'nhentai|nsfw', '成人'),  # 兜底：正常条目不会被 NSFW 规则漏到这里
    (r'password\s*(manager|vault)|keepass|credential', '密码管理'),
    (r'2fa|otp|authenticator|totp', '两步验证'),
    (r'file\s*manager|file\s*explorer|file\s*browser', '文件管理'),
    (r'download\s*manager|downloader|yt-?dlp', '下载工具'),
    (r'torrent|bittorrent', 'BT 下载'),
    (r'music\s*(player|client|streaming|app)', '音乐播放'),
    (r'youtube\s*music', 'YouTube Music 客户端'),
    (r'video\s*(player|client)', '视频播放'),
    (r'media\s*player|audio\s*player|music', '音频播放'),
    (r'youtube|newpipe|libretube|pipepipe|revanced', 'YouTube 第三方客户端'),
    (r'podcast', '播客'),
    (r'radio|streaming', '流媒体'),
    (r'reader|rss|feed', '阅读/订阅'),
    (r'ebook|epub|book', '电子书'),
    (r'comic|manga|番|漫画', '漫画/看番'),
    (r'launcher|home\s*screen', '桌面启动器'),
    (r'\bkeyboard\b|\binput\s*method\b|\bime\b', '输入法'),
    (r'browser|webview', '浏览器'),
    (r'messenger|messaging|chat|sms|whatsapp|telegram', '聊天通讯'),
    (r'mail', '邮件'),
    (r'vpn|proxy|shadowsocks|v2ray|xray|wireguard|tunnel', '代理 / VPN'),
    (r'dns|adblock|ad\s*block|hosts', '去广告 / DNS'),
    (r'firewall|privacy|encrypt|secure|vault', '隐私安全'),
    (r'camera|photo|gallery|image', '图片 / 相册'),
    (r'wallpaper|icon\s*pack|theme|widget', '美化 / 主题'),
    (r'calendar|clock|alarm|timer|stopwatch', '时间管理'),
    (r'notes?|todo|to-do|task', '笔记 / 待办'),
    (r'calculator|math', '计算器'),
    (r'weather', '天气'),
    (r'map|navigation|gps', '地图导航'),
    (r'fitness|workout|gym|health|step', '健康 / 健身'),
    (r'budget|expense|finance|accounting|money|wallet', '记账 / 理财'),
    (r'translat|dictionary', '翻译 / 词典'),
    (r'keyboard|ssh|terminal|shell|git\b|code|editor|ide|developer', '开发工具'),
    (r'file\s*transfer|share|send|airdrop|localsend|wormhole', '文件互传'),
    (r'backup|sync|restore', '备份 / 同步'),
    (r'screen\s*(mirror|cast|stream)|screen\s*cast|scrcpy|\bvnc\b|remote\s*(control|desktop|management|manage|access)', '投屏 / 远程'),
    (r'\bbattery\b|\bcharg|\bpower\b|\bkernel\b|\broot\b|magisk|\bmodule\b|\bsystem\b|\brom\b', '系统工具'),
    (r'\bcleaner\b|\bclean\b|\bbooster\b|\boptimiz|speed\s*test', '系统清理 / 优化'),
    (r'game|emulator|dos|retro', '游戏 / 模拟器'),
    (r'key\s*mapper|automation|macro|click|shortcut', '自动化 / 快捷操作'),
    (r'app\s*store|package\s*manager|installer|apk\s*updater', '应用商店 / 安装器'),
    (r'\btracker|\btrack\b|\bmonitor|\blog\b', '记录 / 追踪'),
    (r'media|player', '影音播放'),
    (r'notes|text', '文本工具'),
    (r'email|news', '资讯'),
]
_ATTR = [
    (r'open[\s\-]?source|foss|free\s*and\s*open', '开源'),
    (r'\bfree\b|no\s*cost', '免费'),
    (r'ad[\s\-]?free|no\s*ads?\b|without\s+ads', '无广告'),
    (r'offline', '离线可用'),
    (r'self[\s\-]?hosted', '自托管'),
    (r'privacy', '注重隐私'),
    (r'material\s*(you|3|design)', 'Material 风格'),
    (r'minimal|simple|lightweight', '简洁轻量'),
    (r'native', '原生应用'),
    (r'cross[\s\-]?platform|multi[\s\-]?platform|all\s*platforms', '跨平台'),
    (r'ai\b|llm|gpt|chatbot', 'AI 能力'),
    (r'self[\s\-]?hosted|server', '可连自建服务'),
    (r'custom|configurable|plugin', '可定制'),
    (r'fast|blazing|performance', '轻快'),
    (r'secure|encrypt|privacy', '安全加密'),
]
_PLATS = [
    (r'youtube\s*music', 'YouTube Music'), (r'youtube', 'YouTube'), (r'bilibili|b站', '哔哩哔哩'),
    (r'jellyfin', 'Jellyfin'), (r'plex', 'Plex'), (r'emby', 'Emby'), (r'reddit', 'Reddit'),
    (r'spotify', 'Spotify'), (r'syncthing', 'Syncthing'), (r'nextcloud', 'Nextcloud'),
    (r'telegram', 'Telegram'), (r'whatsapp', 'WhatsApp'), (r'mastodon', 'Mastodon'), (r'rss', 'RSS'),
]
_HEAD_C = [(re.compile(p, re.I), lab) for p, lab in _HEAD]
_ATTR_C = [(re.compile(p, re.I), lab) for p, lab in _ATTR]
_PLAT_C = [(re.compile(p, re.I), lab) for p, lab in _PLATS]


def zh_from_en(app):
    """返回 (中文摘要, how)。how: 'orig' 原文已是中文 / 'dict' 关键词标签式机翻 / 'fallback' 模板兜底"""
    raw = (app.get('tagline') or app.get('desc') or '').strip() or (app.get('desc') or '')
    raw = _EMOJI.sub('', raw).strip()
    if _CJK.search(raw):
        return raw, 'orig'
    head = ''
    for rx, lab in _HEAD_C:
        if rx.search(raw):
            head = lab
            break
    attrs, plats = [], []
    for rx, lab in _ATTR_C:
        if rx.search(raw) and lab not in attrs:
            attrs.append(lab)
    for rx, lab in _PLAT_C:
        if rx.search(raw) and lab not in plats:
            plats.append(lab)
    # 去掉与正文无关的泛标签
    if head == '隐私安全' and '安全加密' in attrs: attrs.remove('安全加密')
    if head == '隐私安全' and '注重隐私' in attrs: attrs.remove('注重隐私')
    tags = ([head] if head else []) + plats[:2] + attrs[:2]
    if tags:
        return ' · '.join(tags)[:70], 'dict'
    lang = app.get('lang') or ''
    cat = app.get('category') or '开源'
    fb = cat + '类开源应用' + ((' · ' + lang + ' 开发') if lang else '') + ' · 英文简介'
    return fb, 'fallback'


def apply_guard(catalog, verbose=True):
    apps = catalog.get('apps') or []
    kept, removed = [], []
    for a in apps:
        why = sensitive_reason(a)
        if why:
            removed.append({'id': a.get('id'), 'name': a.get('name'), 'tier': a.get('tier'), 'reason': why})
        else:
            kept.append(a)
    kept.sort(key=lambda a: -(a.get('stars') or 0))
    for i, a in enumerate(kept):
        a['rankTotal'] = i + 1
    cnt = {}
    for a in kept:
        k = a.get('categoryKey') or 'tools'
        cnt[k] = cnt.get(k, 0) + 1
    for c in (catalog.get('categories') or []):
        c['count'] = cnt.get(c.get('key'), 0)
    catalog['categories'] = [c for c in (catalog.get('categories') or []) if c.get('count', 0) > 0]
    st = catalog.get('stats') or {}
    com = [a for a in kept if a.get('tier') != 'curated']
    st['total'] = len(kept)
    st['community'] = len(com)
    st['curated'] = len(kept) - len(com)
    st['withWeekly'] = sum(1 for a in kept if a.get('weeklyDelta') is not None)
    st['withFingerprint'] = sum(1 for a in com if (a.get('release') or {}).get('sha256'))
    st['sensitiveFiltered'] = len(removed)
    catalog['stats'] = st
    catalog['apps'] = kept

    # 中文摘要
    zh_added = 0
    for a in com:
        cur = (a.get('tagline') or '').strip()
        if _CJK.search(cur):
            a.pop('taglineZh', None); a.pop('zhMachine', None)
            continue
        zh, how = zh_from_en(a)
        a['taglineZh'] = zh
        if how != 'orig':
            a['zhMachine'] = True
            zh_added += 1
    if verbose:
        print('[guard] removed %d sensitive: %s' % (len(removed), ', '.join(r['id'] + '(' + r['reason'] + ')' for r in removed)))
        print('[guard] kept %d apps (curated %d / community %d); zh summaries added %d' % (len(kept), st['curated'], st['community'], zh_added))
    return catalog