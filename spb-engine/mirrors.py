"""SSH client for the mirror manager's per-user worker."""
import base64
import json
import posixpath
import shlex
from pathlib import Path


class RemoteMirrors:
    def __init__(self, bridge, asset_dir):
        self.bridge, self.asset_dir = bridge, Path(asset_dir)

    def call(self, operation, **values):
        bridge = self.bridge
        if not bridge.connected:
            raise RuntimeError('请先连接服务器')
        # Do not hold Bridge.lock during inspection/probes: the lease heartbeat
        # must keep running while independent SSH channels handle these requests.
        base = bridge.remote_base
        destination = posixpath.join(base, 'mirrors_worker.py')
        bridge.command('umask 077; mkdir -p ' + shlex.quote(base))
        with bridge.client.open_sftp() as sftp:
            content = (self.asset_dir / 'mirrors_worker.py').read_bytes()
            temporary = destination + '.' + bridge.token + '.tmp'
            with sftp.file(temporary, 'w') as stream:
                stream.write(content)
            sftp.chmod(temporary, 0o600)
            sftp.posix_rename(temporary, destination)
        payload = base64.b64encode(json.dumps(dict(operation=operation, **values)).encode()).decode()
        script = ('_spb_python=$(command -v python3 || command -v python) || '
                  '{ echo "镜像源管理需要服务器安装 Python 3.8 或以上版本" >&2; exit 1; }; '
                  '"$_spb_python" ' + shlex.quote(destination) + ' ' + shlex.quote(payload))
        # An interactive Bash reads .bashrc (including the proxy bridge hook),
        # without replacing the environment of any existing user terminal.
        output = bridge.command('bash -ic ' + shlex.quote(script), timeout=85)
        envelopes = [line[len('SPB_MIRRORS_JSON:'):] for line in output.splitlines()
                     if line.startswith('SPB_MIRRORS_JSON:')]
        if not envelopes:
            raise RuntimeError('未收到镜像源检查结果；请确认 Bash 启动文件没有提前退出，且服务器支持 Python 3.8+')
        result = json.loads(envelopes[-1])
        if not result.get('ok'):
            raise RuntimeError(result.get('error', '镜像源操作未完成'))
        return result['data']
