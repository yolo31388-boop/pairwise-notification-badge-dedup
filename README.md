# pairwise-notification-badge-dedup

## 领域

应用开发

## 主题

通知角标同步与本地提醒时区

## 说明

角标按服务端全量同步、通知按会话聚合 id、点击按意图去重。

## 目录

- `mobile/__init__.py`
- `mobile/badgededup.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_badgededup.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
