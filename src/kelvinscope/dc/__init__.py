"""单层有限体积与多层薄片有限元直流求解。"""

from .model import DCError
from .solve import solve_board, solve_project

__all__ = ["DCError", "solve_board", "solve_project"]
