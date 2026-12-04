import random
from typing import List, Tuple, Optional, Dict


def is_valid_6block(board: List[int]) -> bool:
    """
    Проверяет правило 6-блока (глухого забора):
    нельзя строить 6 шашек подряд, если впереди (по ходу движения соперника)
    нет ни одной шашки соперника.
    В нормализованных координатах соперник движется по кругу:
    12 -> 13 -> ... -> 23 -> 0 -> 1 -> ... -> 11.
    """
    opp_path = list(range(12, 24)) + list(range(0, 12))
    streak = 0

    for idx_in_path, pos in enumerate(opp_path):
        if board[pos] > 0:
            streak += 1
            if streak >= 6:
                ahead = opp_path[idx_in_path + 1:]
                if not any(board[p] < 0 for p in ahead):
                    return False
        else:
            streak = 0

    return True


def can_bear_off(board: List[int]) -> bool:
    """Все ли оставшиеся шашки игрока находятся в доме (пункты 18..23)."""
    return all(board[i] <= 0 for i in range(18))


def get_legal_moves(
    board: List[int],
    dice: Tuple[int, int],
    head_exception: bool = False
) -> List[Tuple[List[Tuple[int, int]], List[int]]]:
    """
    Возвращает список легальных ходов в формате:
    [(последовательность_перемещений, итоговая_доска), ...]
    где перемещение — кортеж (откуда, куда), куда == 24 означает выброс шашки.
    """
    d1, d2 = dice
    if d1 == d2:
        dice_orders = [[d1, d1, d1, d1]]
    else:
        dice_orders = [[d1, d2], [d2, d1]]

    # Правило головы: за ход снимается одна шашка. Исключение (две шашки при
    # дубле 3-3, 4-4, 6-6) по правилам Минспорта действует только на первый
    # бросок второго игрока — его и передаёт head_exception.
    max_head_moves = 2 if (head_exception and d1 == d2 and d1 in (3, 4, 6)) else 1

    valid_states = {}

    def dfs(
        curr_board: List[int],
        rem_dice: List[int],
        head_used: int,
        path: List[Tuple[int, int, int]],
        used_sum: int
    ):
        if not rem_dice:
            if path:
                valid_states.setdefault(tuple(curr_board), []).append((len(path), used_sum, path))
            return

        die = rem_dice[0]
        next_dice = rem_dice[1:]
        bear_off_allowed = can_bear_off(curr_board)
        moved = False

        for src in range(24):
            if curr_board[src] <= 0:
                continue
            if src == 0 and head_used >= max_head_moves:
                continue

            dst = src + die
            new_head_used = head_used + (1 if src == 0 else 0)

            # 1. Обычный ход по доске
            if dst < 24:
                if curr_board[dst] >= 0:
                    curr_board[src] -= 1
                    curr_board[dst] += 1
                    dfs(curr_board, next_dice, new_head_used, path + [(src, dst, die)], used_sum + die)
                    curr_board[dst] -= 1
                    curr_board[src] += 1
                    moved = True

            # 2. Выброс шашки из дома
            elif bear_off_allowed:
                is_furthest = all(curr_board[i] <= 0 for i in range(18, src))
                if dst == 24 or (dst > 24 and is_furthest):
                    curr_board[src] -= 1
                    dfs(curr_board, next_dice, new_head_used, path + [(src, 24, die)], used_sum + die)
                    curr_board[src] += 1
                    moved = True

        # Заря не сыграна ни одним ходом — ход заканчивается здесь.
        if not moved and path:
            valid_states.setdefault(tuple(curr_board), []).append((len(path), used_sum, path))

    for order in dice_orders:
        dfs(list(board), order, 0, [], 0)

    if not valid_states:
        return []

    # Все пути, ведущие к допустимым позициям: игрок должен иметь возможность
    # выбрать любой законный маршрут, а не только тот, что нашёлся первым.
    legal_paths = [
        (steps, used_sum, path, state)
        for state, variants in valid_states.items()
        if is_valid_6block(list(state))
        for steps, used_sum, path in variants
    ]

    if not legal_paths:
        return []

    max_steps = max(item[0] for item in legal_paths)
    best_paths = [item for item in legal_paths if item[0] == max_steps]

    if d1 != d2 and max_steps == 1:
        max_die_sum = max(item[1] for item in best_paths)
        best_paths = [item for item in best_paths if item[1] == max_die_sum]

    # Один и тот же маршрут мог встретиться в обоих порядках зар — убираем дубли.
    seen = set()
    moves = []
    for _steps, _sum, path, state in best_paths:
        key = tuple(path)
        if key in seen:
            continue
        seen.add(key)
        moves.append((path, list(state)))

    return moves


class LongNardyGame:
    """
    Менеджер партии в длинные нарды для двух игроков.
    Глобальная доска (индексы 0..23 против часовой стрелки):
      - Белые (+1): голова на 0, дом на 18..23.
      - Чёрные (-1): голова на 12, дом на 6..11.
    """

    def __init__(self):
        self.board: List[int] = [0] * 24
        self.board[0] = 15    # Белые
        self.board[12] = -15  # Чёрные

        self.current_player: int = 1  # 1 = Белые, -1 = Чёрные
        self.turn_number: int = 1
        self.dice: Tuple[int, int] = (0, 0)

        self.available_sequences: List[List[Tuple[int, int]]] = []
        self.current_turn_steps: List[Tuple[int, int]] = []

        self.winner: Optional[int] = None
        self.win_type: Optional[str] = None  # "oin", "mars", "koks"

    def _to_relative_board(self) -> List[int]:
        """Приводит глобальную доску к виду, где голова текущего игрока на 0."""
        if self.current_player == 1:
            return list(self.board)
        return [-x for x in (self.board[12:] + self.board[:12])]

    def _rel_to_global_pos(self, pos: int) -> int:
        """Переводит индекс пункта из относительных координат в глобальные (24 = выброс)."""
        if pos == 24:
            return 24
        if self.current_player == 1:
            return pos
        return (pos + 12) % 24

    def roll_dice(self) -> Tuple[int, int]:
        """Бросает кубики и рассчитывает все легальные полные ходы."""
        if self.winner is not None:
            raise ValueError("Игра уже окончена.")

        self.dice = (random.randint(1, 6), random.randint(1, 6))
        self.current_turn_steps = []

        # Исключение по голове — только первый бросок второго игрока
        head_exception = self.turn_number == 2
        rel_board = self._to_relative_board()

        raw_moves = get_legal_moves(rel_board, self.dice, head_exception=head_exception)
        self.available_sequences = []
        for path, _ in raw_moves:
            global_path = [
                (self._rel_to_global_pos(src), self._rel_to_global_pos(dst), die)
                for src, dst, die in path
            ]
            self.available_sequences.append(global_path)

        return self.dice

    def get_valid_next_steps(self) -> Dict[int, List[int]]:
        """
        Возвращает словарь {откуда: [куда1, куда2, ...]} для текущего клика игрока.
        """
        valid_moves: Dict[int, set] = {}
        step_idx = len(self.current_turn_steps)

        for seq in self.available_sequences:
            if len(seq) > step_idx:
                src, dst, _die = seq[step_idx]
                valid_moves.setdefault(src, set()).add(dst)

        return {k: sorted(list(v)) for k, v in valid_moves.items()}

    def make_step(self, src: int, dst: int) -> bool:
        """
        Выполняет один одиночный шаг шашкой (клик от src к dst).
        """
        valid_next = self.get_valid_next_steps()
        if src not in valid_next or dst not in valid_next[src]:
            return False

        # Какой зарью сыгран шаг — видно из маршрута; при неоднозначности
        # (например, выброс с перебором) берём первый подходящий.
        step_idx = len(self.current_turn_steps)
        candidates = [
            seq for seq in self.available_sequences
            if len(seq) > step_idx and seq[step_idx][0] == src and seq[step_idx][1] == dst
        ]
        die = candidates[0][step_idx][2]

        self.board[src] -= self.current_player
        if dst != 24:
            self.board[dst] += self.current_player

        self.current_turn_steps.append((src, dst, die))

        self.available_sequences = [
            seq for seq in candidates if seq[step_idx][2] == die
        ]

        self._check_win_condition()
        return True

    def used_dice(self) -> List[int]:
        """Зари, уже сыгранные в этом ходу (для затемнения кубиков)."""
        return [step[2] for step in self.current_turn_steps]

    def is_turn_complete(self) -> bool:
        """Проверяет, завершил ли игрок все обязательные перемещения за этот ход."""
        if self.winner is not None:
            return True
        if not self.available_sequences:
            return True
        return all(len(seq) == len(self.current_turn_steps) for seq in self.available_sequences)

    def end_turn(self):
        """Передаёт ход следующему игроку."""
        if not self.is_turn_complete():
            raise ValueError("Нельзя завершить ход: использованы не все доступные кубики.")

        self.current_player *= -1
        self.turn_number += 1
        self.dice = (0, 0)
        self.available_sequences = []
        self.current_turn_steps = []

    def _check_win_condition(self):
        """Проверяет окончание партии и определяет тип победы (оин, марс, кокс)."""
        white_left = sum(x for x in self.board if x > 0)
        black_left = sum(-x for x in self.board if x < 0)

        if white_left == 0:
            self.winner = 1
            self.win_type = self._classify_win(loser_left=black_left, loser_color=-1)
        elif black_left == 0:
            self.winner = -1
            self.win_type = self._classify_win(loser_left=white_left, loser_color=1)

    def _classify_win(self, loser_left: int, loser_color: int) -> str:
        if loser_left < 15:
            return "oin"

        if loser_color == 1:
            koks_zone = [0] + list(range(6, 12))
            if any(self.board[p] > 0 for p in koks_zone):
                return "koks"
        else:
            koks_zone = [12] + list(range(18, 24))
            if any(self.board[p] < 0 for p in koks_zone):
                return "koks"

        return "mars"

