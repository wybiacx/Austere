"""块语法原语的包门面：clamp / diff / lang / result。

全部符号沿用拆包前的下划线命名（消费方是 tools 域、adapter 与测试）；
阶段 9 的私有名提升一并收敛。
"""

from austere.tui.blocks.clamp import (
    _ClampedCommand as _ClampedCommand,
)
from austere.tui.blocks.clamp import (
    _ClampedOutput as _ClampedOutput,
)
from austere.tui.blocks.clamp import (
    _ClampedRenderable as _ClampedRenderable,
)
from austere.tui.blocks.diff import _render_review_diff as _render_review_diff
from austere.tui.blocks.lang import _guess_lang as _guess_lang
from austere.tui.blocks.result import (
    _block as _block,
)
from austere.tui.blocks.result import (
    _branch_body_options as _branch_body_options,
)
from austere.tui.blocks.result import (
    _branch_row as _branch_row,
)
from austere.tui.blocks.result import (
    _capped_code as _capped_code,
)
from austere.tui.blocks.result import (
    _result_block as _result_block,
)
