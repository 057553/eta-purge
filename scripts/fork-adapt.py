#!/usr/bin/env python3
"""把 fork 的适配补丁重新打到上游代码上。

同步上游时由 .github/workflows/sync-upstream.yml 调用：先 merge upstream/main，
再跑本脚本，把 libxposed API 版本门槛、版本号、自更新仓库重新改回 fork 需要的值。

退出码非 0 表示上游结构变了、脚本没能正确适配，需要人工看。
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPSTREAM_REF = os.environ.get("UPSTREAM_REF", "upstream/main")
FORK_REPO = "057553/eta-purge"
MIN_API = "101"
TARGET_API = "102"

MODULE_PROP = "app/src/main/resources/META-INF/xposed/module.prop"
PURGE_CONFIG = "app/src/main/java/io/github/etapurge/PurgeConfig.java"
BUILD_GRADLE = "app/build.gradle.kts"
BUILD_LOCAL = "scripts/build-local.sh"
CHECK_APK = "scripts/check-apk.py"
README = "README.md"
MARKER = ".fork-upstream"

FORK_NOTE = """> **本仓库是 fork（`057553/eta-purge`）**
>
> 自动同步上游 `dfkcj/eta-purge`，每次同步后重新打这些补丁：
>
> - `META-INF/xposed/module.prop`：`minApiVersion=101`、`targetApiVersion=102`（上游写 100）。
>   新版 LSPosed（framework v2.2.3，`libxposed` 只实现 API 101 / 102）遇到 `targetApiVersion=100`
>   会直接 `refuse to enable unsupported module io.github.etapurge (targetVersion=100)`，模块启用不了。
> - 版本号 = 上游版本补丁位 +1（versionCode 同理 +1），避免和上游 tag 撞车。
> - `DEFAULT_UPDATE_REPO` 指向本 fork，避免自更新又拉回 API 100 的包。
> - 其余代码、资源、提示词与规则与上游一致（签名沿用仓库里的 keystore，可覆盖安装）。
>
> **来源说明**"""


def sh(*args, check=True):
    p = subprocess.run(args, cwd=ROOT, capture_output=True, text=True)
    if check and p.returncode != 0:
        sys.exit("命令失败: %s\n%s\n%s" % (" ".join(args), p.stdout, p.stderr))
    return p.stdout


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def write(path, text):
    with open(os.path.join(ROOT, path), "w", encoding="utf-8") as f:
        f.write(text)


def upstream_sha():
    return sh("git", "rev-parse", UPSTREAM_REF).strip()


def parse_prop(text):
    out = {}
    order = []
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            if k not in out:
                order.append(k)
            out[k] = v
    return out, order


def bump_patch(version):
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)$", version.strip())
    if not m:
        sys.exit("上游 versionName 不是 X.Y.Z：%r" % version)
    return "%s.%s.%d" % (m.group(1), m.group(2), int(m.group(3)) + 1)


def tag_exists(tag):
    return bool(sh("git", "tag", "-l", tag).strip())


def main():
    up = upstream_sha()
    up_prop_text = sh("git", "show", "%s:%s" % (UPSTREAM_REF, MODULE_PROP))
    up_prop, order = parse_prop(up_prop_text)
    up_name = up_prop.get("version")
    up_code = int(up_prop.get("versionCode", "0"))
    if not up_name:
        sys.exit("上游 module.prop 没有 version 字段")

    # 版本号：上游补丁位 +1，撞 tag 就继续 +1；versionCode 按“补丁位差值”递增，
    # 保证我们自己的连续发布（1.8.3 / 1.8.4 / 1.8.5 …）versionCode 也单调递增
    up_patch = int(up_name.split(".")[2])
    new_name = bump_patch(up_name)
    while tag_exists("v" + new_name):
        new_name = bump_patch(new_name)
    new_code = up_code + max(1, int(new_name.split(".")[2]) - up_patch)
    print("upstream %s (%s/%d) -> fork %s (%d)" % (up, up_name, up_code, new_name, new_code))

    # 1. module.prop
    prop = dict(up_prop)
    prop["minApiVersion"] = MIN_API
    prop["targetApiVersion"] = TARGET_API
    prop["version"] = new_name
    prop["versionCode"] = str(new_code)
    keys = ["minApiVersion", "targetApiVersion"] + [k for k in order if k not in
            ("minApiVersion", "targetApiVersion", "version", "versionCode")]
    keys += [k for k in prop if k not in keys and k not in ("version", "versionCode")]
    keys += ["version", "versionCode"]
    write(MODULE_PROP, "\n".join("%s=%s" % (k, prop[k]) for k in keys) + "\n")

    # 2. PurgeConfig.java
    cfg = read(PURGE_CONFIG)
    n = 0
    cfg, c = re.subn(r'MODULE_VERSION_NAME\s*=\s*"[^"]*"',
                     'MODULE_VERSION_NAME = "%s"' % new_name, cfg, count=1)
    n += c
    cfg, c = re.subn(r"MODULE_VERSION_CODE\s*=\s*\d+",
                     "MODULE_VERSION_CODE = %d" % new_code, cfg, count=1)
    n += c
    cfg, c = re.subn(r'DEFAULT_UPDATE_REPO\s*=\s*"[^"]*"',
                     'DEFAULT_UPDATE_REPO = "%s"' % FORK_REPO, cfg, count=1)
    n += c
    if n != 3:
        sys.exit("PurgeConfig.java 适配失败（命中 %d/3），上游可能改了字段名" % n)
    write(PURGE_CONFIG, cfg)

    # 3. app/build.gradle.kts
    gradle = read(BUILD_GRADLE)
    gradle, c1 = re.subn(r"versionCode\s*=\s*\d+", "versionCode = %d" % new_code, gradle, count=1)
    gradle, c2 = re.subn(r'versionName\s*=\s*"[^"]*"', 'versionName = "%s"' % new_name, gradle, count=1)
    if c1 != 1 or c2 != 1:
        sys.exit("app/build.gradle.kts 适配失败")
    write(BUILD_GRADLE, gradle)

    # 4. scripts/build-local.sh 默认值（可选文件）
    if os.path.exists(os.path.join(ROOT, BUILD_LOCAL)):
        s = read(BUILD_LOCAL)
        s, c1 = re.subn(r'VERSION_CODE="\$\{VERSION_CODE:-\d+\}"',
                        'VERSION_CODE="${VERSION_CODE:-%d}"' % new_code, s, count=1)
        s, c2 = re.subn(r'VERSION_NAME="\$\{VERSION_NAME:-[^}]*\}"',
                        'VERSION_NAME="${VERSION_NAME:-%s}"' % new_name, s, count=1)
        if c1 == 1 and c2 == 1:
            write(BUILD_LOCAL, s)
        else:
            print("  (build-local.sh 默认版本号未命中，跳过)")

    # 5. scripts/check-apk.py 的 API 断言
    if os.path.exists(os.path.join(ROOT, CHECK_APK)):
        s = read(CHECK_APK)
        s = re.sub(r'"minApiVersion=\d+"', '"minApiVersion=%s"' % MIN_API, s)
        s = re.sub(r'"targetApiVersion=\d+"', '"targetApiVersion=%s"' % TARGET_API, s)
        write(CHECK_APK, s)

    # 6. README fork 说明
    rd = read(README)
    if "本仓库是 fork" not in rd:
        rd = rd.replace("# Eta Purge", "# Eta Purge\n\n" + FORK_NOTE, 1)
        write(README, rd)

    # 7. 仓库指向：发布页 / 反馈链接 / 更新仓库全部指回本 fork
    webui = "app/src/main/assets/webui/index.html"
    if os.path.exists(os.path.join(ROOT, webui)):
        s = read(webui).replace("github.com/dfkcj/eta-purge", "github.com/" + FORK_REPO)
        write(webui, s)
    rd = read(README)
    rd = (rd.replace("github.com/dfkcj/eta-purge", "github.com/" + FORK_REPO)
            .replace("https://github.com/dfkcj>", "https://github.com/057553>"))
    rd = re.sub(r"完整更新内容见 \[[^\]]*\]\(https://github\.com/[^)]*\)",
                "完整更新内容见 [Releases](https://github.com/%s/releases)" % FORK_REPO, rd)
    write(README, rd)
    cfg = read(PURGE_CONFIG)
    if "KEY_UPDATE_REPO.equals(key)" not in cfg:
        lock = ("        // 更新仓库锁定为本 fork：忽略配置里可能残留的上游仓库值\n"
                "        if (KEY_UPDATE_REPO.equals(key)) return DEFAULT_UPDATE_REPO;\n")
        anchor = "    public static String getString(SharedPreferences p, String key) {\n"
        if anchor not in cfg:
            sys.exit("PurgeConfig.getString 结构变了，无法加更新仓库锁")
        cfg = cfg.replace(anchor, anchor + lock, 1)
        write(PURGE_CONFIG, cfg)

    # 8. 记录已同步的上游提交
    write(MARKER, up + "\n")
    print("适配完成:", new_name, new_code)


if __name__ == "__main__":
    main()
