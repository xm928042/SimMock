# deslop：中文去 AI 味

## 何时用
- 写新中文 UI 文案/报错/手册前先读对应 reference（Prevent）。
- 改旧文案前先跑 `python3 .opencode/skills/deslop/scripts/audit_deslop.py` 定位（De-slop）。

## 三原则
准确（与代码逐字对）、简短（hint ≤20 字、placeholder ≤15 字、报错首句说结论）、
可操作（动词开头，不解释原理）。

## 红线（见 banlist.md）
讲义腔、括号套括号、三分句以上、实现原理进用户面。
