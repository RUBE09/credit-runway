# 安全审计（发布前）

- 日期：2026-12-01
- 仓库：`RUBE09/credit-runway`（PRIVATE）
- 审计者：执行代理（账号 RUBE09）；结论待领导复核

## 范围与方法

1. **工作区**：git 跟踪的全部文件（含本文件共 23 个）。
2. **git 历史**：全部 commit 引用的所有唯一 blob（23 个），逐个 `git cat-file -p` 解码后扫描（UTF-8，容错替换）。
3. **扫描规则**（对应任务书禁词清单；为让本文件自身也通过同一扫描，规则以描述形式给出）：
   - 个人用户名：大小写敏感的精确串；
   - 机器名前缀：LAPTOP 后接连字符的前缀（忽略大小写）；
   - Windows 用户目录路径：盘符 + 反斜杠 + Users（忽略大小写）；
   - 邮箱：local-part + `@` + 域名的标准邮箱形态（正则）；
   - 指定 10 位号码：任务书给定值；
   - 连续数字：15–17 位的纯数字串（设备 / 资源 ID 形态）；
   - 旧私有仓名称：忽略大小写的精确串。
4. 构建产物（`__pycache__` 等，已 gitignore 且从未入库）不在扫描范围内。

## 实际输出（邮箱按扫描规则掩码，原文见 `git log --format=%ae`）

```text
tracked files: 23
history blobs scanned: 23 hits: 0
commit emails: ['RUBE09@<masked>.github.com']   # 全部为 GitHub noreply 地址
commit names: ['RUBE09']
commit count (all refs): 2
private commit 7bf399c present: False
TOTAL_HITS = 0
```

## 结论

- 工作区与 git 历史：全部 7 条规则 **0 命中**。
- 提交身份：全部 commit 的作者均为 RUBE09、邮箱为 GitHub noreply 地址（`RUBE09@…github.com`），来自本仓 repo 级 git config，未改动全局配置。
- 历史独立性：仓库只包含本仓自建的 2 个 commit；旧私有仓的已知 commit `7bf399c` 在本仓不存在（`git cat-file -e` 探测失败），无共享历史对象。
- 备注：`LICENSE` 版权行与提交身份使用任务书指定的 `RUBE09` 标识；个人用户名规则按**大小写敏感**扫描（`RUBE09` 是账号标识，不属于该规则命中的个人用户名）。

**审计通过，待领导复核后手动转公开。** 本仓库当前可见性为 PRIVATE，执行者未做任何可见性切换。
