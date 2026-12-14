// SPDX-License-Identifier: LicenseRef-Proprietary
// Copyright (c) 2026 Darcel King. All rights reserved.
// Proprietary — see LICENSE in repository root.
pragma solidity >=0.8.20 <0.10.0;

// ── ERC-20 (self-contained — no external package dependency) ──────────────────

interface IERC20 {
    function balanceOf(address account) external view returns (uint256);
    function transfer(address to, uint256 amount) external returns (bool);
    function approve(address spender, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
}

/// @dev Minimal safe-transfer helpers for non-standard ERC-20s (e.g. USDT,
///      which does not return a bool and requires resetting allowance to 0
///      before changing it). Equivalent semantics to OpenZeppelin's
///      SafeERC20, vendored inline so this contract has zero external
///      package dependencies and compiles with a bare solc binary.
library SafeERC20Lib {
    function safeTransfer(IERC20 token, address to, uint256 amount) internal {
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20.transfer.selector, to, amount));
    }

    function forceApprove(IERC20 token, address spender, uint256 amount) internal {
        bytes memory approveCall = abi.encodeWithSelector(IERC20.approve.selector, spender, amount);
        if (!_callOptionalReturnBool(token, approveCall)) {
            _callOptionalReturn(token, abi.encodeWithSelector(IERC20.approve.selector, spender, 0));
            _callOptionalReturn(token, approveCall);
        }
    }

    function _callOptionalReturn(IERC20 token, bytes memory data) private {
        (bool success, bytes memory returndata) = address(token).call(data);
        require(success, "SafeERC20Lib: call failed");
        if (returndata.length > 0) {
            require(abi.decode(returndata, (bool)), "SafeERC20Lib: operation did not succeed");
        }
    }

    function _callOptionalReturnBool(IERC20 token, bytes memory data) private returns (bool) {
        (bool success, bytes memory returndata) = address(token).call(data);
        return success && (returndata.length == 0 || abi.decode(returndata, (bool)));
    }
}

// ── Aave V3 ───────────────────────────────────────────────────────────────────

interface IFlashLoanSimpleReceiver {
    function executeOperation(
        address asset,
        uint256 amount,
        uint256 premium,
        address initiator,
        bytes calldata params
    ) external returns (bool);
}

interface IAavePool {
    function flashLoanSimple(
        address receiverAddress,
        address asset,
        uint256 amount,
        bytes calldata params,
        uint16 referralCode
    ) external;

    /**
     * @notice Liquidates an undercollateralized position.
     * @param collateralAsset  The address of the collateral asset seized from the borrower
     * @param debtAsset        The address of the debt asset repaid on the borrower's behalf
     * @param user             The borrower being liquidated
     * @param debtToCover      Amount of debt to repay (max 50% of the debt, Aave close factor)
     * @param receiveAToken    If true, receive the corresponding aToken instead of the underlying
     */
    function liquidationCall(
        address collateralAsset,
        address debtAsset,
        address user,
        uint256 debtToCover,
        bool receiveAToken
    ) external;
}

// ── Uniswap V3 (original SwapRouter — deadline-based ABI) ─────────────────────

interface IUniswapV3Router {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint24  fee;
        address recipient;
        uint256 deadline;
        uint256 amountIn;
        uint256 amountOutMinimum;
        uint160 sqrtPriceLimitX96;
    }
    function exactInputSingle(ExactInputSingleParams calldata params)
        external payable returns (uint256 amountOut);
}

// ═════════════════════════════════════════════════════════════════════════════
//  LiquidationExecutor
//
//  Zero-capital Aave V3 flash-liquidation executor.
//
//  Flow (triggered by flashLiquidate()):
//    1. Owner calls flashLiquidate(collateralAsset, debtAsset, borrower,
//       debtToCover, swapFeeTier, minProfit)
//    2. Aave lends `debtToCover` of `debtAsset` to this contract
//    3. executeOperation() calls Aave's liquidationCall(), seizing
//       `collateralAsset` (underlying, not aToken) plus the liquidation bonus
//    4. If collateralAsset != debtAsset, swap seized collateral back to
//       debtAsset via Uniswap V3 to obtain enough to repay the flash loan
//    5. Profit check: post-swap debtAsset balance must cover
//       (debtToCover + premium + minProfit)
//    6. Approve Aave repayment; profit remains in the contract
//    7. Owner calls withdraw() to collect profit
//
//  Security:
//    - onlyOwner and onlyPool guards on all state-changing entry points
//    - Profit floor enforced before repayment approval — reverts (no funds
//      lost) if the liquidation + swap would be unprofitable
//    - No external calls outside of Aave Pool and the Uniswap V3 router
// ═════════════════════════════════════════════════════════════════════════════

contract LiquidationExecutor is IFlashLoanSimpleReceiver {
    using SafeERC20Lib for IERC20;

    // ── State ─────────────────────────────────────────────────────────────────
    address public immutable owner;
    address public immutable aavePool;
    address public immutable swapRouter;
    bool    public paused;

    // Reentrancy guard status (1 = not entered, 2 = entered).
    uint256 private _reentrancyStatus = 1;

    // ── Events ────────────────────────────────────────────────────────────────
    event LiquidationExecuted(
        address indexed borrower,
        address indexed collateralAsset,
        address indexed debtAsset,
        uint256 debtCovered,
        uint256 collateralSeized,
        uint256 profit
    );
    event ProfitWithdrawn(address indexed token, address indexed to, uint256 amount);
    event EmergencyPause(address indexed by, bool paused);

    // ── Modifiers ─────────────────────────────────────────────────────────────
    modifier onlyOwner() {
        require(msg.sender == owner, "LE: not owner");
        _;
    }

    modifier onlyPool() {
        require(msg.sender == aavePool, "LE: not pool");
        _;
    }

    modifier whenNotPaused() {
        require(!paused, "LE: paused");
        _;
    }

    /// @dev Defense-in-depth against reentrancy via malicious token hooks
    ///      during the collateral swap. Applied to the Aave callback and
    ///      withdrawals — NOT to flashLiquidate(), because it legitimately
    ///      nests into executeOperation() within the same transaction.
    modifier nonReentrant() {
        require(_reentrancyStatus == 1, "LE: reentrant call");
        _reentrancyStatus = 2;
        _;
        _reentrancyStatus = 1;
    }

    // ── Constructor ───────────────────────────────────────────────────────────
    constructor(address _aavePool, address _swapRouter) {
        require(_aavePool != address(0), "LE: zero pool");
        require(_swapRouter != address(0), "LE: zero router");
        owner      = msg.sender;
        aavePool   = _aavePool;
        swapRouter = _swapRouter;
    }

    /// @notice Toggle emergency pause (circuit breaker). Only owner.
    function setPaused(bool _paused) external onlyOwner {
        paused = _paused;
        emit EmergencyPause(msg.sender, _paused);
    }

    // ── Trigger flash-liquidation ─────────────────────────────────────────────

    /**
     * @notice Flash-borrow `debtAsset`, liquidate `borrower`'s undercollateralized
     *         position, swap the seized collateral back to `debtAsset`, repay the
     *         flash loan, and keep the remainder as profit. Only the owner may call.
     * @param collateralAsset The collateral asset to seize from the borrower
     * @param debtAsset       The debt asset to flash-borrow and repay on the borrower's behalf
     * @param borrower        The undercollateralized account (health factor < 1.0)
     * @param debtToCover     Amount of debt to repay (max 50% of borrower's debt)
     * @param swapFeeTier     Uniswap V3 fee tier for the collateral→debtAsset swap
     * @param minProfit       Minimum net profit required (debtAsset decimals) — reverts if unmet
     */
    function flashLiquidate(
        address collateralAsset,
        address debtAsset,
        address borrower,
        uint256 debtToCover,
        uint24  swapFeeTier,
        uint256 minProfit
    ) external onlyOwner whenNotPaused {
        bytes memory params = abi.encode(collateralAsset, borrower, swapFeeTier, minProfit);
        IAavePool(aavePool).flashLoanSimple(
            address(this),
            debtAsset,
            debtToCover,
            params,
            0   // referral code
        );
    }

    // ── Aave callback ─────────────────────────────────────────────────────────

    function executeOperation(
        address asset,       // debtAsset (flash-borrowed)
        uint256 amount,      // debtToCover
        uint256 premium,     // Aave flash-loan fee
        address initiator,
        bytes calldata params
    ) external override onlyPool nonReentrant returns (bool) {
        require(initiator == address(this), "LE: invalid initiator");
        _processLiquidation(asset, amount, premium, params);
        return true;
    }

    /// @dev Split out of executeOperation() to keep each function's local
    ///      stack usage within the legacy codegen's depth limit.
    function _processLiquidation(
        address asset,
        uint256 amount,
        uint256 premium,
        bytes calldata params
    ) private {
        (address collateralAsset, address borrower, uint24 swapFeeTier, uint256 minProfit) =
            abi.decode(params, (address, address, uint24, uint256));

        // Balance of debtAsset this contract held before the flash loan arrived
        // (e.g. un-withdrawn profit from earlier runs). Profit is measured
        // relative to it so old balances can never mask a losing liquidation.
        uint256 preexisting = IERC20(asset).balanceOf(address(this)) - amount;
        uint256 repayAmount = amount + premium;
        uint256 collateralSeized = _liquidateAndSwap(
            asset, amount, collateralAsset, borrower, swapFeeTier, repayAmount
        );
        uint256 profit = _checkProfitAndRepay(asset, repayAmount, minProfit, preexisting);

        emit LiquidationExecuted(borrower, collateralAsset, asset, amount, collateralSeized, profit);
    }

    /// @dev Split out of executeOperation() to keep each function's local
    ///      stack usage within the legacy codegen's depth limit.
    function _liquidateAndSwap(
        address debtAsset,
        uint256 debtToCover,
        address collateralAsset,
        address borrower,
        uint24 swapFeeTier,
        uint256 repayAmount
    ) private returns (uint256 collateralSeized) {
        collateralSeized = _liquidate(debtAsset, debtToCover, collateralAsset, borrower);
        // Swap seized collateral back to debtAsset to repay the flash loan
        if (collateralAsset != debtAsset) {
            _swapCollateral(collateralAsset, debtAsset, swapFeeTier, collateralSeized, repayAmount);
        }
    }

    /// @dev Runs liquidationCall and returns the collateral received. Only the
    ///      balance *delta* counts as seized: pre-existing collateral (stuck
    ///      tokens, earlier profit) is never swapped or counted.
    function _liquidate(
        address debtAsset,
        uint256 debtToCover,
        address collateralAsset,
        address borrower
    ) private returns (uint256 collateralSeized) {
        // Approve Aave pool to pull debtAsset for liquidationCall
        IERC20(debtAsset).forceApprove(aavePool, debtToCover);

        uint256 collateralBefore = IERC20(collateralAsset).balanceOf(address(this));
        // receiveAToken = false: receive the underlying collateral
        IAavePool(aavePool).liquidationCall(collateralAsset, debtAsset, borrower, debtToCover, false);
        uint256 collateralAfter = IERC20(collateralAsset).balanceOf(address(this));

        if (collateralAsset == debtAsset) {
            // Same-asset liquidation: Aave pulled up to debtToCover and paid
            // collateral in the same token, so only the net change is
            // observable; this is an upper bound (exact when the full
            // debtToCover was consumed). The profit check in
            // _checkProfitAndRepay is exact regardless.
            collateralSeized = collateralAfter + debtToCover > collateralBefore
                ? collateralAfter + debtToCover - collateralBefore
                : 0;
        } else {
            collateralSeized = collateralAfter - collateralBefore;
        }
        require(collateralSeized > 0, "LE: nothing seized");
    }

    function _swapCollateral(
        address collateralAsset,
        address debtAsset,
        uint24 swapFeeTier,
        uint256 amountIn,
        uint256 repayAmount
    ) private {
        IERC20(collateralAsset).forceApprove(swapRouter, amountIn);
        IUniswapV3Router.ExactInputSingleParams memory swapParams =
            IUniswapV3Router.ExactInputSingleParams({
                tokenIn:           collateralAsset,
                tokenOut:          debtAsset,
                fee:               swapFeeTier,
                recipient:         address(this),
                deadline:          block.timestamp,
                amountIn:          amountIn,
                // Must yield at least enough to cover repayment; the swap
                // itself reverts (no funds lost) if this floor is unreachable.
                amountOutMinimum:  repayAmount,
                sqrtPriceLimitX96: 0
            });
        IUniswapV3Router(swapRouter).exactInputSingle(swapParams);
    }

    /// @dev Split out of executeOperation() to keep each function's local
    ///      stack usage within the legacy codegen's depth limit.
    function _checkProfitAndRepay(
        address asset,
        uint256 repayAmount,
        uint256 minProfit,
        uint256 preexisting
    ) private returns (uint256 profit) {
        uint256 finalAssetBalance = IERC20(asset).balanceOf(address(this));
        require(finalAssetBalance >= preexisting + repayAmount, "LE: cannot repay flash loan");
        profit = finalAssetBalance - preexisting - repayAmount;
        require(profit >= minProfit, "LE: profit below floor");

        // Aave pulls repayAmount from this contract; remaining profit stays here.
        IERC20(asset).forceApprove(aavePool, repayAmount);
    }

    // ── Admin ─────────────────────────────────────────────────────────────────

    /// Withdraw any ERC-20 token (profit or stuck tokens) to owner.
    function withdraw(address token) external onlyOwner nonReentrant {
        uint256 bal = IERC20(token).balanceOf(address(this));
        require(bal > 0, "LE: nothing to withdraw");
        IERC20(token).safeTransfer(owner, bal);
        emit ProfitWithdrawn(token, owner, bal);
    }

    /// Sweep native ETH sent accidentally.
    function withdrawEth() external onlyOwner nonReentrant {
        uint256 bal = address(this).balance;
        require(bal > 0, "LE: no ETH");
        (bool ok, ) = payable(owner).call{value: bal}("");
        require(ok, "LE: ETH transfer failed");
    }

    // ── Fallback ──────────────────────────────────────────────────────────────
    receive() external payable {}
}
