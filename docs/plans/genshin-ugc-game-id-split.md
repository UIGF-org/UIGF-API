# UIGF API 原神数据包拆分计划

UIGF API 提供三个原神数据包。`genshin` 只包含原神本体角色和武器，`ugc` 只包含千星奇遇，`genshinfull` 是请求时由前两个包组合出来的虚拟包。持久化数据只保留 `genshin` 和 `ugc`。

## In scope

- 保留 `genshin`、`starrail`、`zzz`，新增可读取的 `ugc` 与 `genshinfull`。
- 将 `Weapon.json` 与角色数据归入 `genshin`，将 `BeyondItem.json` 归入 `ugc`。
- 让翻译、反查、识别、字典下载和校验和支持虚拟的 `genshinfull`。
- 保持 `/refresh/genshin` 作为唯一原神刷新入口，一次抓取并更新两个持久化包。
- 刷新时清理历史遗留的 `game_id=5`、`dict/genshinfull` 文件和 Redis 命名空间。
- 更新管理端、接口文档、迁移说明和回归测试。

## Decisions

### Game IDs

内部数据库只保留以下 ID

- `genshin` → `1`
- `starrail` → `2`
- `zzz` → `3`
- `ugc` → `4`

`genshinfull` 是 API 级虚拟 ID，不对应新的数据库分区。

### Data source boundary

- `genshin` 使用 `Weapon.json` 与 `Avatar/*`。
- `ugc` 使用 `BeyondItem.json`。
- `genshinfull` 在请求时合并前两者，冲突 ID 直接报错。

### Data extraction

一次下载和解压 Snap.Metadata ZIP，生成三个内存结果。刷新只把前两个结果写入数据库和 Redis。组合结果只用于生成当前响应、MD5 和刷新日志中的唯一条目数。

```mermaid
flowchart TD
    A[Snap.Metadata ZIP] --> B[一次下载与解压]
    B --> C[Weapon.json + Avatar/*]
    B --> D[BeyondItem.json]
    C --> E[genshin game_id 1]
    D --> F[ugc game_id 4]
    E --> G[genshinfull 请求时组合]
    F --> G
```

### Refresh and publication

`/refresh/genshin` 共享一次抓取，构建并发布 `genshin` 和 `ugc` 两套字典，在一个数据库事务中替换 game ID 1、4，并清理历史 game ID 5。Redis 只为两个持久化包建立缓存命名空间。刷新日志的总条目数使用组合包的唯一条目数，分包数量单独记录。

`genshinfull` 的翻译、反查、识别、字典和 MD5 由 game ID 1、4 的数据即时组合。它不生成独立的 `dict/genshinfull` 文件，也不建立 game ID 5 的缓存。

## Implementation plan

1. **调整游戏集合和契约**
   - 将 `genshinfull` 从持久化 `game_name_id_map` 中移出，保留在可读取游戏集合中。
   - 刷新路由和管理端只允许 `genshin`、`starrail`、`zzz`。

2. **实现虚拟组合读取**
   - 翻译、反查和识别对 `genshinfull` 查询 game ID 1 与 4。
   - 字典和 MD5 在内存中组合响应。
   - 未完成首次刷新前，组合字典返回 404，不创建空文件。

3. **重构原神刷新**
   - 只写入 game ID 1、4。
   - 清理历史 game ID 5、旧 `dict/genshinfull` 文件和 Redis namespace。
   - 组合包只生成内存校验值和唯一条目统计。

4. **更新管理端和文档**
   - 管理端只显示原神、星铁和绝区零刷新卡。
   - `ugc`、`genshinfull` 只出现在读取日志筛选中。
   - 说明虚拟组合和迁移后的数据存储边界。

5. **迁移验收**
   - 执行一次 `/refresh/genshin`。
   - 验证 game ID 1 只含本体，game ID 4 只含 UGC。
   - 验证 game ID 5 和 `dict/genshinfull` 被清理。
   - 验证 `genshinfull` 响应等于两个持久化包的并集。

## Verification

- 抓取测试覆盖 base、UGC、组合结果，以及同名和跨语言 ID 冲突。
- API 测试覆盖虚拟组合的翻译、反查、识别、字典和 MD5。
- 刷新测试确认只替换两个数据库分区，并清理历史组合分区。
- 回滚测试确认数据库或文件发布失败时两个持久化包一起恢复。
- 运行 pytest、Node 语法检查、Scoped Ruff 检查和 diff 检查。
