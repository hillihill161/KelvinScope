"""单层有限体积与多层薄片有限元直流求解。"""

from ..electrothermal import check_inputs as check_electrothermal_inputs
from ..electrothermal import run_electrothermal
from .model import DCError
from .solve import solve_board, solve_project

__all__ = [
    "DCError",
    "check_electrothermal_inputs",
    "run_electrothermal",
    "solve_board",
    "solve_project",
]
