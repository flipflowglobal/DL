# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.algorithms.mcts — Monte Carlo Tree Search for DeFi trade planning.

Algorithm (UCT — Upper Confidence Trees, Kocsis & Szepesvári 2006):
  1. Selection:  traverse tree using UCB1 until leaf
     UCB1: a* = argmax_a [ Q(s,a)/N(s,a) + C·√(ln N(s)/N(s,a)) ]
  2. Expansion:  add one child to the leaf
  3. Simulation: random rollout from child to depth limit
  4. Backprop:   update Q(s,a) and N(s,a) along the path with the
                 discounted return  Q(s,a) ← r(s,a) + γ·G(s')  — the
                 immediate reward of every tree edge is included, and
                 terminal states are never rolled out past.

Application to DeFi:
  State:  (price, inventory, gas_price, regime)
  Actions: [BUY, SELL, HOLD, ARB_UNISWAP, ARB_CURVE, FLASH_LOAN]
  Reward:  USD PnL after transaction costs

AMAF (All Moves As First) prior optional for action generalisation.
"""
from __future__ import annotations

import math
from typing import Callable, Dict, List, Optional

import random as _random


class MCTSNode:
    __slots__ = ("state", "parent", "action", "children", "n_visits", "total_value",
                 "untried_actions", "reward", "terminal")

    def __init__(
        self,
        state,
        parent: Optional["MCTSNode"] = None,
        action: Optional[int] = None,
        actions: Optional[List[int]] = None,
        reward: float = 0.0,
        terminal: bool = False,
    ) -> None:
        self.state   = state
        self.reward  = float(reward)      # immediate reward of the edge parent → self
        self.terminal = bool(terminal)
        self.parent  = parent
        self.action  = action
        self.children: List["MCTSNode"] = []
        self.n_visits: int = 0
        self.total_value: float = 0.0
        self.untried_actions: List[int] = list(actions or [])

    @property
    def q_value(self) -> float:
        return self.total_value / (self.n_visits + 1e-9)

    def ucb1(self, C: float) -> float:
        if self.parent is None or self.n_visits == 0:
            return float("inf")
        return self.q_value + C * math.sqrt(math.log(self.parent.n_visits + 1) / self.n_visits)

    def is_fully_expanded(self) -> bool:
        return len(self.untried_actions) == 0

    def best_child(self, C: float) -> "MCTSNode":
        return max(self.children, key=lambda c: c.ucb1(C))

    def expand(self, action: int, next_state, actions: List[int],
               reward: float = 0.0, terminal: bool = False) -> "MCTSNode":
        child = MCTSNode(next_state, parent=self, action=action, actions=actions,
                         reward=reward, terminal=terminal)
        self.untried_actions.remove(action)
        self.children.append(child)
        return child

    def backprop(self, value: float, gamma: float = 1.0) -> None:
        """
        Propagate a return estimate ``value`` = G(self.state) to the root:
        each node accumulates Q = r(edge) + γ·G(child state) (iterative).
        """
        node: Optional[MCTSNode] = self
        g = float(value)
        while node is not None:
            q = node.reward + gamma * g if node.parent is not None else g
            node.n_visits += 1
            node.total_value += q
            g = q
            node = node.parent


class MCTSPlanner:
    """
    Monte Carlo Tree Search planner for multi-step DeFi trade sequencing.

    Parameters
    ----------
    actions        : list of available action indices
    transition_fn  : fn(state, action) → (next_state, reward, done)
    rollout_fn     : fn(state) → value  (optional; default random rollout)
    n_simulations  : number of MCTS iterations per search
    max_depth      : maximum rollout depth
    C              : UCB exploration constant (√2 is theoretical optimal)
    gamma          : discount factor for rollout rewards
    seed           : random seed
    """

    def __init__(
        self,
        actions:       List[int],
        transition_fn: Callable,
        rollout_fn:    Optional[Callable] = None,
        n_simulations: int   = 200,
        max_depth:     int   = 10,
        C:             float = 1.414,
        gamma:         float = 0.99,
        seed:          Optional[int] = None,
    ) -> None:
        self.actions       = actions
        self.transition    = transition_fn
        self.rollout_fn    = rollout_fn
        self.n_simulations = n_simulations
        self.max_depth     = max_depth
        self.C             = C
        self.gamma         = gamma
        if not actions:
            raise ValueError("actions must be non-empty")
        if n_simulations < 1:
            raise ValueError("n_simulations must be >= 1")
        # Private RNG — never reseed the global `random` module.
        self._rng = _random.Random(seed)
        self._action_values: Dict[int, float] = {a: 0.0 for a in actions}

    def search(self, root_state) -> int:
        """
        Run MCTS from root_state and return the best action.
        """
        root = MCTSNode(state=root_state, actions=list(self.actions))

        for _ in range(self.n_simulations):
            node = self._select(root)
            if not self._is_terminal(node):
                node = self._expand(node)
            value = 0.0 if node.terminal else self._rollout(node)
            node.backprop(value, self.gamma)

        # Pick action with highest visit count (robust choice)
        best = max(root.children, key=lambda c: c.n_visits)
        self._action_values = {
            c.action: c.q_value for c in root.children if c.action is not None
        }
        return best.action

    def _select(self, node: MCTSNode) -> MCTSNode:
        while node.is_fully_expanded() and node.children:
            node = node.best_child(self.C)
        return node

    def _is_terminal(self, node: MCTSNode) -> bool:
        return node.terminal or (len(node.untried_actions) == 0 and len(node.children) == 0)

    def _expand(self, node: MCTSNode) -> MCTSNode:
        if not node.untried_actions:
            return node
        action = int(self._rng.choice(node.untried_actions))
        next_state, reward, done = self.transition(node.state, action)
        child_actions = [] if done else list(self.actions)
        return node.expand(action, next_state, child_actions, reward=reward, terminal=done)

    def _rollout(self, node: MCTSNode) -> float:
        if self.rollout_fn is not None:
            return self.rollout_fn(node.state)
        state = node.state
        total = 0.0
        discount = 1.0
        for _ in range(self.max_depth):
            action = int(self._rng.choice(self.actions))
            state, reward, done = self.transition(state, action)
            total += discount * reward
            discount *= self.gamma
            if done:
                break
        return total

    @property
    def action_values(self) -> Dict[int, float]:
        """Q-values for each action from last search."""
        return dict(self._action_values)

    def action_probabilities(self, temperature: float = 1.0) -> Dict[int, float]:
        """Softmax over action Q-values."""
        qs = [self._action_values.get(a, 0.0) / (temperature + 1e-8) for a in self.actions]
        max_q = max(qs)
        exps = [math.exp(q - max_q) for q in qs]
        total = sum(exps)
        return {a: exps[i] / total for i, a in enumerate(self.actions)}
