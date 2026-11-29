"""HARA 自治体小车 · 逻辑仿真骨架。

分层（依赖只能往下，不能往上）：

    run / scenario        ← 只有这一层同时认识 SUT 和故障层
      ├── faultlayer      ← 独立：不 import modules / invariants
      ├── invariants      ← 独立：只读 trace
      └── modules (SUT)   ← 不 import faultlayer / invariants
            └── bus / protocol / kernel / world / trace

这条依赖规则不是约定，是 ``tests/test_isolation.py`` 里逐条断言的对象。
"""

__version__ = "0.1.0"
