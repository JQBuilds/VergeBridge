"""Per-user Linux mirror inspection and reversible configuration (stdlib only).

Executed in a fresh interactive Bash over SSH, never through sudo. Compatible
with Python 3.8+. stdout is a marked JSON envelope; configuration secrets stay
on the server and are redacted in all responses.
"""
import ast
import base64
import configparser
import difflib
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib import error, request
from urllib.parse import urlsplit, urlunsplit

MARKER = 'SPB_MIRRORS_JSON:'
LIMIT = 1024 * 1024
ENV_KEYS = ('PIP_INDEX_URL', 'PIP_EXTRA_INDEX_URL', 'PIP_CONFIG_FILE', 'PIP_NO_INDEX',
            'PIP_FIND_LINKS', 'PIP_PROXY', 'CONDA_CHANNELS', 'CONDARC', 'CONDA_PREFIX', 'HF_ENDPOINT',
            'MODELSCOPE_DOMAIN', 'MODELSCOPE_ENDPOINT', 'MODELSCOPE_PREFER_AI_SITE',
            'http_proxy', 'https_proxy', 'all_proxy', 'HTTP_PROXY', 'HTTPS_PROXY',
            'ALL_PROXY', 'no_proxy', 'NO_PROXY')


def safe_url(url):
    try:
        parts = urlsplit(url)
        host = parts.hostname or ''
        if ':' in host:
            host = '[' + host + ']'
        if parts.port:
            host += ':' + str(parts.port)
        if parts.username is not None:
            host = '***@' + host
        path = re.sub(r'/t/[^/]+', '/t/***', parts.path)
        return urlunsplit((parts.scheme, host, path, 'REDACTED' if parts.query else '', ''))
    except ValueError:
        return '[无效地址]'


def redact(text):
    text = re.sub(r'(?im)^([ +\-]?\s*[^=\n:]*(?:password|token|secret|credential|api[_-]?key|authorization|username)'
                  r'[^=\n:]*\s*[:=]\s*).+$', r'\1***', str(text))
    return re.sub(r'[a-z][a-z0-9+.-]*://[^\s\x00-\x20\'"<>]+', lambda m: safe_url(m.group()), text)


def validate_url(value, https_only=False):
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 33 for c in value):
        raise ValueError('请输入完整的源地址')
    parts = urlsplit(value)
    if (parts.scheme not in (('https',) if https_only else ('https', 'http'))
            or not parts.hostname or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment):
        raise ValueError('源地址应为不含账号、密码、查询参数的 HTTP(S) 地址；配置新源请使用 HTTPS')
    _ = parts.port
    return value.rstrip('/')


def run(argv, env=None, timeout=10):
    done = subprocess.run([str(x) for x in argv], capture_output=True, text=True,
                          encoding='utf-8', errors='replace', timeout=timeout, env=env)
    if done.returncode:
        raise ValueError(redact((done.stderr or done.stdout or '命令执行失败')[-2500:]))
    return done.stdout[:LIMIT]


def digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def read_file(path, limit=LIMIT):
    try:
        with Path(path).open('rb') as stream:
            data = stream.read(limit + 1)
    except FileNotFoundError:
        return None
    if len(data) > limit:
        raise ValueError('配置文件超过 1MB，未读取或修改')
    return data


def atomic_write(path, data, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.spb-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, str(path))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def patch_pip(data, url):
    text = data.decode('utf-8-sig') if data is not None else ''
    parser = configparser.RawConfigParser(strict=True)
    parser.read_string(text)
    lines = text.splitlines(keepends=True)
    newline = '\r\n' if '\r\n' in text else '\n'
    section, start, end = '', None, len(lines)
    for i, line in enumerate(lines):
        match = re.match(r'^\s*\[([^]]+)\]', line)
        if match:
            if start is not None:
                end = i
                break
            section = match.group(1)
            if section == 'global':
                start = i
    if start is None:
        if lines and not lines[-1].endswith(('\n', '\r')):
            lines[-1] += newline
        lines.extend(['[global]' + newline, 'index-url = ' + url + newline])
    else:
        found = False
        i = start + 1
        while i < end:
            match = re.match(r'^(\s*)index-url\s*[:=]', lines[i], re.I)
            if match:
                # Remove a multiline old value as one setting, not stray INI lines.
                last = i + 1
                while (last < end and lines[last].strip() and lines[last][0].isspace()
                       and len(lines[last]) - len(lines[last].lstrip()) > len(match.group(1))):
                    if lines[last].lstrip().startswith(('#', ';')):
                        break
                    last += 1
                lines[i:last] = [match.group(1) + 'index-url = ' + url + newline]
                found = True
                break
            i += 1
        if not found:
            if end and not lines[end - 1].endswith(('\n', '\r')):
                lines[end - 1] += newline
            lines.insert(end, 'index-url = ' + url + newline)
    changed = ''.join(lines)
    configparser.RawConfigParser(strict=True).read_string(changed)
    return (('\ufeff' if data and data.startswith(b'\xef\xbb\xbf') else '') + changed).encode('utf-8')


def conda_channel_base(value):
    """Accept both URL strings and conda.models.channel.Channel JSON objects.

    Channel.__json__/dump serialize scheme, location and name separately.
    auth/token are deliberately excluded from the reconstructed base URL.
    """
    if isinstance(value, str) and value.strip():
        return value.rstrip('/')
    if isinstance(value, dict):
        for key in ('base_url', 'url'):
            if isinstance(value.get(key), str) and value[key]:
                return value[key].rstrip('/')
        location, name, scheme = value.get('location'), value.get('name'), value.get('scheme') or 'https'
        if isinstance(location, str) and location and isinstance(scheme, str):
            if name is not None and not isinstance(name, str):
                raise ValueError('Conda 频道名称格式无法识别')
            return scheme + '://' + '/'.join(x.strip('/') for x in (location, name or '') if x)
    raise ValueError('Conda 返回了无法识别的频道地址格式')


def conda_named_channel(name, effective):
    custom = effective.get('custom_channels') or {}
    if not isinstance(custom, dict):
        raise ValueError('Conda custom_channels 格式无法识别')
    # Match longest custom-channel prefix, including label/subchannel suffixes.
    matches = [key for key in custom if isinstance(key, str) and
               (name == key or name.startswith(key + '/'))]
    if matches:
        key = max(matches, key=len)
        value = custom[key]
        base = conda_channel_base(value)
        # String settings name the parent location; serialized Channels already
        # include their own name. Avoid appending conda-forge twice.
        has_name = isinstance(value, dict) and isinstance(value.get('name'), str) and value['name']
        if not has_name and not base.endswith('/' + key):
            base += '/' + key
        return base + name[len(key):]
    return conda_channel_base(effective.get('channel_alias') or 'https://conda.anaconda.org') + '/' + name


def conda_channel_urls(value, effective, depth=0):
    if depth > 8:
        raise ValueError('Conda 频道存在过深或循环的组合配置')
    if isinstance(value, (list, tuple)):
        return [url for item in value for url in conda_channel_urls(item, effective, depth + 1)]
    if isinstance(value, dict):
        for key in ('channels', '_channels'):
            if isinstance(value.get(key), (list, tuple)):
                return conda_channel_urls(value[key], effective, depth + 1)
        return [conda_channel_base(value)]
    if isinstance(value, str):
        if value == 'nodefaults': return []
        if value == 'defaults':
            return conda_channel_urls(effective.get('default_channels') or [], effective, depth + 1)
        return [value] if '://' in value else [conda_named_channel(value, effective)]
    raise ValueError('Conda 频道条目格式无法识别')


PY_INFO = r'''
import sys, os, json
try:
    from importlib.metadata import version, PackageNotFoundError
except ImportError:
    from importlib_metadata import version, PackageNotFoundError
versions = {}
for name in ('pip', 'conda', 'huggingface-hub', 'modelscope', 'modelscope-hub'):
    try: versions[name] = version(name)
    except PackageNotFoundError: versions[name] = None
print('SPB_INFO:' + json.dumps({'python':sys.executable, 'prefix':sys.prefix,
    'base_prefix':sys.base_prefix, 'version':sys.version.split()[0], 'packages':versions}))
'''


class MirrorService:
    def __init__(self, home=None, base=None):
        self.home = Path(home or Path.home()).resolve()
        self.base = Path(base or self.home / '.config/ssh-proxy-bridge')

    @contextmanager
    def writing(self):
        self.base.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(str(self.base / 'mirror-write.lock'), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            with os.fdopen(fd, 'r+b') as stream:
                if os.name == 'nt':
                    import msvcrt
                    if os.fstat(stream.fileno()).st_size == 0:
                        stream.write(b'0')
                        stream.flush()
                    stream.seek(0)
                    try: msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    except OSError: raise ValueError('另一个镜像源写入操作正在进行，请稍后重试')
                else:
                    import fcntl
                    try: fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError: raise ValueError('另一个镜像源写入操作正在进行，请稍后重试')
                yield  # Closing the descriptor also releases locks after crashes.
        except BaseException:
            raise

    def user_path(self, path):
        path = Path(path).expanduser().resolve()
        try:
            path.relative_to(self.home)
        except ValueError:
            raise ValueError('仅支持修改当前用户目录内的配置，不修改系统配置')
        return path

    def interpreter(self, value):
        if not value:
            return str(Path(sys.executable).resolve())
        path = Path(value.replace('~/', str(self.home) + '/', 1)).expanduser()
        if not path.is_absolute() or not path.is_file():
            raise ValueError('找不到所选 Python；请填写服务器上的 Python 可执行文件绝对路径')
        return str(path)

    def info(self, python):
        output = run([python, '-c', PY_INFO])
        return json.loads(next(line[9:] for line in output.splitlines() if line.startswith('SPB_INFO:')))

    def conda(self, prefix=''):
        candidates = [os.environ.get('CONDA_EXE', ''), shutil.which('conda')]
        for name in ('miniconda3', 'anaconda3', 'miniforge3', 'mambaforge'):
            candidates.append(str(self.home / name / 'bin/conda'))
        if prefix:
            p = Path(prefix)
            candidates.extend([str(p / 'bin/conda'), str(p.parent.parent / 'bin/conda')])
        return next((str(p) for p in candidates if p and Path(p).is_file()), '')

    def discover(self):
        candidates = [sys.executable, shutil.which('python3')]
        for pattern in ('*/bin/python', '.venv/bin/python', '*/.venv/bin/python',
                        'miniconda3/envs/*/bin/python', 'anaconda3/envs/*/bin/python',
                        'miniforge3/envs/*/bin/python'):
            candidates.extend(str(p) for p in self.home.glob(pattern))
        listing = read_file(self.home / '.conda/environments.txt')
        if listing:
            candidates.extend(str(Path(line) / 'bin/python') for line in listing.decode('utf-8').splitlines() if line)
        environments, seen = [], set()
        for path in candidates:
            # Do not resolve symlinks: a venv's python often points at the system binary.
            if path and Path(path).is_file() and str(path) not in seen:
                seen.add(str(path))
                environments.append({'python': str(path), 'name': str(path)})
        return {'environments': environments[:60], 'conda': self.conda()}

    def route(self, url, mode='current'):
        proxies = request.getproxies_environment()
        parts = urlsplit(url)
        proxy = proxies.get(parts.scheme) or proxies.get('all')
        if mode == 'direct':
            return '强制直连'
        if mode == 'proxy':
            return '强制代理：' + safe_url(proxy) if proxy else '无可用代理'
        if request.proxy_bypass_environment(parts.netloc, proxies):
            return '直连（匹配 NO_PROXY）'
        return '代理：' + safe_url(proxy) if proxy else '直连（未配置代理）'

    def inspect(self, python):
        python = self.interpreter(python)
        info = self.info(python)
        warnings = ['基于新建 Bash 会话和所选 Python 检测；已有终端、命令参数与运行中任务可能不同。']
        pip = {'installed': bool(info['packages']['pip']), 'index': 'https://pypi.org/simple',
               'extra': '', 'source': '默认', 'files': [], 'settings': {}}
        if pip['installed']:
            try:
                values = {}
                for line in run([python, '-m', 'pip', 'config', 'list']).splitlines():
                    if '=' in line:
                        key, value = line.split('=', 1)
                        try: value = ast.literal_eval(value)
                        except (ValueError, SyntaxError): pass
                        values[key] = str(value)
                for key in ('install.index-url', 'global.index-url'):
                    if key in values:
                        pip['index'], pip['source'] = values[key], key
                        break
                if os.environ.get('PIP_INDEX_URL'):
                    pip['index'], pip['source'] = os.environ['PIP_INDEX_URL'], 'PIP_INDEX_URL 环境变量'
                    warnings.append('PIP_INDEX_URL 会覆盖配置文件；切换源后请检查该环境变量。')
                pip['extra'] = os.environ.get('PIP_EXTRA_INDEX_URL') or values.get('install.extra-index-url') or values.get('global.extra-index-url', '')
                pip['settings'] = {k: redact(v) for k, v in values.items() if any(
                    k.endswith('.' + n) for n in ('index-url', 'extra-index-url', 'no-index', 'find-links', 'proxy', 'trusted-host'))}
                for line in run([python, '-m', 'pip', 'config', 'debug']).splitlines():
                    if ', exists:' in line:
                        pip['files'].append(line.strip())
                if pip['extra']:
                    warnings.append('存在 extra-index-url；它仍可参与选包，单改主镜像不会移除它。')
                if os.environ.get('PIP_CONFIG_FILE'):
                    warnings.append('PIP_CONFIG_FILE 指向额外配置文件，可能覆盖用户级设置。')
                if os.environ.get('PIP_NO_INDEX') or values.get('global.no-index') or values.get('install.no-index'):
                    warnings.append('检测到 no-index 设置，请核对是否禁用了索引。')
            except Exception as exc:
                pip['error'] = redact(exc)
        pip['route'] = self.route(pip['index'])
        if pip['settings'].get('global.proxy') or pip['settings'].get('install.proxy') or os.environ.get('PIP_PROXY'):
            pip['route'] = '存在 pip 专用代理，需结合连接实测'
            warnings.append('pip 的专用 proxy 配置可能覆盖环境分流，请核对配置与覆盖项。')
        pip['index'], pip['extra'] = redact(pip['index']), redact(pip['extra'])
        conda = {'executable': self.conda(info['prefix']), 'channels': [], 'sources': {}}
        if conda['executable']:
            try:
                env = os.environ.copy()
                env['CONDA_PREFIX'] = info['prefix']
                effective_config = json.loads(run([conda['executable'], 'config', '--show', 'channels',
                    'default_channels', 'custom_channels', 'channel_alias', 'proxy_servers', '--json'], env=env))
                if not isinstance(effective_config, dict):
                    raise ValueError('Conda 返回的配置不是对象格式')
                conda['effective'] = effective_config
                conda['channels'] = conda['effective'].get('channels', [])
                sources_config = json.loads(run([conda['executable'], 'config', '--show-sources', '--json'], env=env))
                if not isinstance(sources_config, dict):
                    raise ValueError('Conda 返回的配置来源不是对象格式')
                # Only channel-related values; never send tokens or unrelated config.
                conda['sources'] = {k: {n: v for n, v in value.items() if n in (
                    'channels', 'default_channels', 'custom_channels', 'channel_alias', 'proxy_servers')}
                    for k, value in sources_config.items() if isinstance(value, dict)}
            except Exception as exc:
                conda['error'] = redact(exc)
        if os.environ.get('CONDA_CHANNELS') or os.environ.get('CONDARC'):
            warnings.append('Conda 存在环境变量覆盖；其他层级的频道也可能合并，请以刷新后的配置为准。')
        conda['urls'] = []
        effective = conda.get('effective', {})
        channels = conda['channels']
        if not isinstance(channels, (list, tuple)):
            channels = []
            conda['error'] = 'Conda 频道列表格式无法识别，其他源的检查不受影响'
        for channel in channels:
            try:
                urls = conda_channel_urls(channel, effective)
                label = channel if isinstance(channel, str) else channel.get('name', '频道') if isinstance(channel, dict) else '频道'
                for url in urls:
                    conda['urls'].append({'channel': str(label), 'url': safe_url(url), 'route': self.route(url)
                        if not effective.get('proxy_servers') else '存在 Conda 专用代理，需实测'})
            except Exception as exc:
                conda['error'] = '部分 Conda 频道无法解析：' + redact(exc) + '；其他源的检查不受影响'
        if effective.get('proxy_servers'):
            warnings.append('Conda 配置了 proxy_servers；按环境规则进行的连接检测不等于 Conda 进程的实际线路。')
        hf = os.environ.get('HF_ENDPOINT', 'https://huggingface.co')
        ms = os.environ.get('MODELSCOPE_DOMAIN') or ('www.modelscope.ai' if os.environ.get(
            'MODELSCOPE_PREFER_AI_SITE', '').lower() in ('1', 'true', 'yes') else 'www.modelscope.cn')
        if '://' not in ms:
            ms = 'https://' + ms
        if info['packages']['modelscope-hub'] and os.environ.get('MODELSCOPE_ENDPOINT'):
            ms = os.environ['MODELSCOPE_ENDPOINT']
        elif os.environ.get('MODELSCOPE_ENDPOINT'):
            warnings.append('检测到 MODELSCOPE_ENDPOINT；当前旧版 ModelScope 是否支持它需按 SDK 版本核对。')
        models = [dict(name='Hugging Face', url=hf, installed=bool(info['packages']['huggingface-hub'])),
                  dict(name='ModelScope', url=ms, installed=bool(info['packages']['modelscope'] or info['packages']['modelscope-hub']))]
        for model in models:
            model['route'] = self.route(model['url'])
            model['url'] = safe_url(model['url'])
        return self.clean({'info': info, 'pip': pip, 'conda': conda, 'models': models,
            'environment': {k: redact(os.environ[k]) for k in ENV_KEYS if k in os.environ},
            'warnings': warnings, 'system': self.system_sources(), 'backups': self.history(),
            'checked_at': time.strftime('%Y-%m-%d %H:%M:%S %z')})

    def clean(self, value):
        if isinstance(value, str): return redact(value)
        if isinstance(value, dict): return {redact(k): ('***' if v else v)
            if str(k).lower() in ('auth', 'token', 'password', 'secret', 'credentials', 'api_key', 'authorization')
            else self.clean(v) for k, v in value.items()}
        if isinstance(value, list): return [self.clean(v) for v in value]
        return value

    def system_sources(self):
        result = {'apt': [], 'docker': [], 'notes': []}
        paths = [Path('/etc/apt/sources.list')]
        paths += sorted(Path('/etc/apt/sources.list.d').glob('*.list'))
        paths += sorted(Path('/etc/apt/sources.list.d').glob('*.sources'))
        for path in paths[:40]:
            try:
                raw = read_file(path)
                if raw:
                    text = '\n'.join(line for line in raw.decode('utf-8', 'replace').splitlines()
                                     if not line.lstrip().startswith('#'))
                    urls = re.findall(r'https?://[^\s\]"<>]+', text)
                    result['apt'].append({'file': str(path), 'urls': list(dict.fromkeys(safe_url(x) for x in urls))})
            except (OSError, ValueError) as exc:
                result['notes'].append(str(path) + ': ' + redact(exc))
        for path in (Path('/etc/docker/daemon.json'), self.home / '.config/docker/daemon.json'):
            try:
                raw = read_file(path)
                if raw:
                    result['docker'].append({'file': str(path), 'mirrors': json.loads(raw).get('registry-mirrors', [])})
            except (OSError, ValueError) as exc:
                result['notes'].append(str(path) + ': ' + redact(exc))
        docker = shutil.which('docker')
        if docker:
            try:
                result['docker_running'] = json.loads(run([docker, 'info', '--format', '{{json .RegistryConfig.Mirrors}}'], timeout=4))
            except Exception:
                result['notes'].append('Docker 运行配置无法读取：服务未运行或当前账号无权限。')
        return result

    def target(self, kind, scope, info):
        if kind == 'conda':
            return self.user_path(self.home / '.condarc')
        if kind != 'pip':
            raise ValueError('只支持配置 pip 和 Conda 用户源')
        if scope == 'site':
            prefix = Path(info['prefix']).resolve()
            if prefix == Path(info['base_prefix']).resolve() and not (prefix / 'conda-meta').is_dir():
                raise ValueError('所选 Python 不是虚拟环境；请选择用户级配置或项目环境')
            return self.user_path(prefix / 'pip.conf')
        if scope != 'user':
            raise ValueError('无效的配置范围')
        xdg = os.environ.get('XDG_CONFIG_HOME')
        return self.user_path((Path(xdg) if xdg else self.home / '.config') / 'pip/pip.conf')

    def conda_content(self, original, channels, executable):
        if not executable:
            raise ValueError('未找到 Conda，无法安全编辑 YAML 配置')
        if not isinstance(channels, list) or not 1 <= len(channels) <= 12:
            raise ValueError('请填写 1–12 个完整的频道地址')
        channels = list(dict.fromkeys(validate_url(x, https_only=True) for x in channels))
        with tempfile.TemporaryDirectory(prefix='spb-conda-') as folder:
            path = Path(folder) / 'condarc'
            path.write_bytes(original or b'')
            current = json.loads(run([executable, 'config', '--file', path, '--get', 'channels', '--json']))
            if 'channels' in current.get('get', {}):
                run([executable, 'config', '--file', path, '--remove-key', 'channels', '--json'])
            for channel in channels:
                run([executable, 'config', '--file', path, '--append', 'channels', channel, '--json'])
            return read_file(path)

    def preview(self, args):
        info = self.info(self.interpreter(args.get('python')))
        kind, scope = args.get('kind'), args.get('scope', 'user')
        target = self.target(kind, scope, info)
        original = read_file(target)
        if kind == 'pip':
            content = patch_pip(original, validate_url(args.get('url'), https_only=True))
        else:
            content = self.conda_content(original, args.get('channels'), self.conda(info['prefix']))
        plan_id = uuid.uuid4().hex
        plan = {'id': plan_id, 'kind': kind, 'target': str(target), 'original_hash': digest(original),
                'content': base64.b64encode(content).decode(), 'created': time.time(),
                'mode': stat.S_IMODE(target.stat().st_mode) if original is not None else 0o600}
        atomic_write(self.base / 'mirror-plans' / (plan_id + '.json'), json.dumps(plan).encode())
        diff = ''.join(difflib.unified_diff((original or b'').decode('utf-8-sig').splitlines(True),
                    content.decode('utf-8-sig').splitlines(True), fromfile=str(target), tofile=str(target)))
        return {'id': plan_id, 'target': str(target), 'changed': content != original,
                'diff': redact(diff), 'note': '只修改此文件；环境变量、其他层级配置和命令参数仍可能覆盖或合并。'}

    def record(self, directory, identifier):
        if not isinstance(identifier, str) or not re.fullmatch('[a-f0-9]{32}', identifier):
            raise ValueError('无效的记录标识')
        path = self.base / directory / (identifier + '.json')
        raw = read_file(path, limit=2 * LIMIT)
        if raw is None:
            raise ValueError('记录不存在')
        return path, json.loads(raw)

    def apply(self, identifier):
        with self.writing():
            return self._apply(identifier)

    def _apply(self, identifier):
        plan_path, plan = self.record('mirror-plans', identifier)
        if time.time() - plan['created'] > 900:
            raise ValueError('预览超过 15 分钟，请重新预览')
        target = self.user_path(plan['target'])
        original = read_file(target)
        if digest(original) != plan['original_hash']:
            raise ValueError('配置在预览后发生变化，请重新刷新和预览，未覆盖文件')
        content = base64.b64decode(plan['content'])
        if content == original:
            return {'message': '配置已一致，无需修改'}
        backup_id = uuid.uuid4().hex
        backup = {'id': backup_id, 'kind': plan['kind'], 'target': str(target), 'created': time.time(),
            'original': base64.b64encode(original).decode() if original is not None else None,
            'expected_hash': digest(content), 'mode': plan['mode'], 'restored': False}
        atomic_write(self.base / 'mirror-backups' / (backup_id + '.json'), json.dumps(backup).encode())
        # Recheck after saving the backup so a concurrent edit is not overwritten.
        if digest(read_file(target)) != plan['original_hash']:
            raise ValueError('配置在操作期间发生变化，未覆盖文件')
        atomic_write(target, content, plan['mode'])
        plan_path.unlink()
        return {'message': '源配置已保存，原配置已备份；请刷新核对是否有覆盖项', 'backup_id': backup_id}

    def history(self):
        result = []
        for path in (self.base / 'mirror-backups').glob('*.json'):
            try:
                record = json.loads(read_file(path, limit=2 * LIMIT))
                result.append({key: record[key] for key in ('id', 'kind', 'target', 'created', 'restored')})
            except (ValueError, KeyError, OSError, TypeError):
                continue
        return sorted(result, key=lambda x: x['created'], reverse=True)[:50]

    def restore(self, identifier):
        with self.writing():
            return self._restore(identifier)

    def _restore(self, identifier):
        path, saved = self.record('mirror-backups', identifier)
        target = self.user_path(saved['target'])
        original = base64.b64decode(saved['original']) if saved['original'] is not None else None
        current = read_file(target)
        if digest(current) == digest(original):
            message = '配置已经是备份时的原值'
        else:
            if digest(current) != saved['expected_hash']:
                raise ValueError('配置在切换后被其他程序或手动修改，已保留最新配置；请手动核对备份')
            if original is None:
                target.unlink()
            else:
                atomic_write(target, original, saved['mode'])
            message = '已恢复备份时的配置'
        saved['restored'] = True
        atomic_write(path, json.dumps(saved).encode())
        return {'message': message}

    def probe(self, args):
        url = validate_url(args.get('url'))
        mode = args.get('mode', 'current')
        if mode not in ('current', 'direct', 'proxy'):
            raise ValueError('无效检测线路')
        proxies = request.getproxies_environment()
        proxy = proxies.get(urlsplit(url).scheme) or proxies.get('all')
        if mode == 'proxy' and not proxy:
            raise ValueError('当前会话没有可用代理，请先开启代理并刷新检查')
        actual = proxies if mode == 'current' else ({} if mode == 'direct' else {'http': proxy, 'https': proxy})
        if actual.get('all'):
            actual.setdefault('http', actual['all'])
            actual.setdefault('https', actual['all'])
        cap = 256 * 1024 if args.get('sample') else 4096
        route = self.route(url, mode)
        old = {key: os.environ.get(key) for key in ('no_proxy', 'NO_PROXY')}
        try:
            if mode == 'proxy':
                os.environ['no_proxy'] = os.environ['NO_PROXY'] = ''
            opener = request.build_opener(request.ProxyHandler(actual))
            req = request.Request(url, headers={'User-Agent': 'SSHProxyBridge-MirrorCheck/1.0',
                'Range': 'bytes=0-' + str(cap - 1), 'Accept-Encoding': 'identity'})
            started = time.monotonic()
            try:
                response = opener.open(req, timeout=6)
            except error.HTTPError as exc:
                response = exc  # An HTTP refusal is reachable, not a network timeout.
            first = time.monotonic() - started
            with response:
                chunks, total = [], 0
                read_chunk = getattr(response, 'read1', response.read)
                while total < cap and time.monotonic() - started < 12:
                    chunk = read_chunk(min(32768, cap - total))
                    if not chunk: break
                    chunks.append(chunk)
                    total += len(chunk)
                data = b''.join(chunks)
                final = response.geturl()
                status = response.code
            elapsed = time.monotonic() - started
            return {'url': safe_url(url), 'final_url': safe_url(final), 'status': status,
                    'route': route, 'final_route': self.route(final, mode), 'bytes': len(data),
                    'first_byte_s': round(first, 3), 'total_s': round(elapsed, 3),
                    'sample_kb_s': round(len(data) / 1024 / max(elapsed, 0.001), 1),
                    'checked_at': time.strftime('%Y-%m-%d %H:%M:%S %z')}
        finally:
            for key, value in old.items():
                if value is None: os.environ.pop(key, None)
                else: os.environ[key] = value

    def dispatch(self, args):
        operation = args.get('operation')
        if operation == 'discover': return self.discover()
        if operation == 'inspect': return self.inspect(args.get('python'))
        if operation == 'preview': return self.preview(args)
        if operation == 'apply': return self.apply(args.get('id'))
        if operation == 'restore': return self.restore(args.get('id'))
        if operation == 'probe': return self.probe(args)
        raise ValueError('不支持的镜像源操作')


def main():
    try:
        args = json.loads(base64.b64decode(sys.argv[1]))
        result = {'ok': True, 'data': MirrorService().dispatch(args)}
    except Exception as exc:
        result = {'ok': False, 'error': redact(exc)}
    print(MARKER + json.dumps(result, ensure_ascii=True))


if __name__ == '__main__':
    main()
