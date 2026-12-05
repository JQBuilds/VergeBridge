"""Domain rules shared by Bash downloads and remote editor proxy settings."""
import ipaddress
import re


DEFAULT_DIRECT_DOMAINS = ",".join((
    ".modelscope.cn", ".modelscope.net", ".hf-mirror.com",
    ".tuna.tsinghua.edu.cn", ".mirrors.ustc.edu.cn",
    ".mirrors.aliyun.com", ".pypi.aliyun.com", ".npmmirror.com",
    ".mirrors.cloud.tencent.com", ".mirrors.huaweicloud.com",
    ".repo.huaweicloud.com", ".mirrors.sjtug.sjtu.edu.cn",
    ".mirror.sjtu.edu.cn", ".mirrors.bfsu.edu.cn", ".mirrors.nju.edu.cn",
    ".mirrors.cernet.edu.cn", ".pypi.doubanio.com", ".gitee.com",
    # Mainland OSS targets used by download redirects; do not bypass all aliyuncs.com.
    ".oss-cn-beijing.aliyuncs.com", ".oss-cn-hangzhou.aliyuncs.com",
    ".oss-cn-shanghai.aliyuncs.com", ".oss-cn-shenzhen.aliyuncs.com",
    ".oss-cn-guangzhou.aliyuncs.com", ".oss-cn-wulanchabu.aliyuncs.com",
    ".cn-beijing.oss.aliyuncs.com", ".cn-hangzhou.oss.aliyuncs.com",
    ".cn-shanghai.oss.aliyuncs.com", ".cn-shenzhen.oss.aliyuncs.com",
    ".cn-guangzhou.oss.aliyuncs.com", ".cn-wulanchabu.oss.aliyuncs.com",
))
LOOPBACK_DOMAINS = ("localhost", "127.0.0.1", "::1")


def normalize_domains(value: str) -> str:
    """Accept domains/IPs, never URLs, shell code, or a bypass-everything wildcard."""
    if not isinstance(value, str) or len(value) > 8192:
        raise ValueError("直连域名需要是文本，长度不能超过 8192 个字符")
    result = []
    for item in re.split(r"[,，\s]+", value.strip()):
        if not item:
            continue
        item = item.lower()
        if not re.fullmatch(r"[a-z0-9.:-]+", item):
            raise ValueError(f"无效直连域名：{item}。请填写域名或 IP，不要填写网址、端口或通配符。")
        try:
            ipaddress.ip_address(item)
        except ValueError:
            name = item.removeprefix(".")
            labels = name.split(".")
            if len(name) > 253 or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                for part in labels
            ):
                raise ValueError(f"无效直连域名：{item}。请填写域名或 IP，不要填写网址、端口或通配符。")
            # A leading dot gives suffix matches a domain boundary across clients.
            item = "." + name if "." in name and not re.fullmatch(r"[0-9.]+", name) else name
        if item not in result:
            result.append(item)
    return ",".join(result)
