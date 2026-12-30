"""Country-aware platform fee, payout rail, break-even, and ranking calculator.

Models real published fees including fixed per-sale fees (which heavily penalize low-ticket
₹500 / ~$6 sales on USD-denominated platforms like Gumroad in India) and monthly SaaS overhead.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PlatformRule:
    id: str
    label: str
    tier: str
    pct_fee: float
    fixed_usd: float
    monthly_usd: float
    payout_rail_in: str
    min_payout_usd: float
    crowd_score: int  # 1-5 built-in marketplace discovery
    pricing_control: str
    notes: str


# Real published fee structures (India-specific payout constraints verified Dec 2026)
PLATFORM_RULES: tuple[PlatformRule, ...] = (
    PlatformRule(
        id="udemy_coupon",
        label="Udemy (Your Coupon / Referral)",
        tier="bulk_bundle",
        pct_fee=3.0,
        fixed_usd=0.0,
        monthly_usd=0.0,
        payout_rail_in="Payoneer / PayPal (bank via Payoneer)",
        min_payout_usd=0.0,
        crowd_score=5,
        pricing_control="medium (tiers + coupons)",
        notes="Highest net % on ₹500–₹1,000 courses with zero monthly fee; manual Bulk Uploader.",
    ),
    PlatformRule(
        id="udemy_organic",
        label="Udemy (Organic Marketplace)",
        tier="bulk_bundle",
        pct_fee=63.0,
        fixed_usd=0.0,
        monthly_usd=0.0,
        payout_rail_in="Payoneer / PayPal (bank via Payoneer)",
        min_payout_usd=0.0,
        crowd_score=5,
        pricing_control="low (Udemy sets sales)",
        notes="Free built-in Java buyer traffic — earns even when you do zero marketing.",
    ),
    PlatformRule(
        id="gumroad_direct",
        label="Gumroad (Direct Sale)",
        tier="api_full",
        pct_fee=12.9,  # 10% Gumroad + 2.9% processing
        fixed_usd=0.80,  # $0.50 Gumroad + $0.30 processing
        monthly_usd=0.0,
        payout_rail_in="PayPal only (no India bank deposit)",
        min_payout_usd=10.0,
        crowd_score=2,
        pricing_control="full (exact ₹ price + codes)",
        notes="Fixed $0.80 fee eats ~13% of a ₹500 sale! Weekly payouts; best for $15–$49+ bundles.",
    ),
    PlatformRule(
        id="gumroad_discover",
        label="Gumroad (Discover Marketplace)",
        tier="api_full",
        pct_fee=30.0,
        fixed_usd=0.0,
        monthly_usd=0.0,
        payout_rail_in="PayPal only (no India bank deposit)",
        min_payout_usd=10.0,
        crowd_score=3,
        pricing_control="full (exact ₹ price + codes)",
        notes="Flat 30% includes processing fee; weekly payouts once balance >= $10 (~₹1,000).",
    ),
    PlatformRule(
        id="teachable",
        label="Teachable (Starter est.)",
        tier="api_full",
        pct_fee=7.9,  # 5% transaction + ~2.9% processing
        fixed_usd=0.30,
        monthly_usd=39.0,
        payout_rail_in="Stripe / PayPal (check India eligibility)",
        min_payout_usd=0.0,
        crowd_score=1,
        pricing_control="full (exact ₹ price + quizzes)",
        notes="Requires steady monthly sales to cover fixed SaaS plan; full API v2 automation.",
    ),
    PlatformRule(
        id="vimeo_thinkific",
        label="Vimeo + Thinkific (Basic est.)",
        tier="api_hybrid",
        pct_fee=2.9,
        fixed_usd=0.30,
        monthly_usd=69.0,  # Thinkific + Vimeo combined estimate
        payout_rail_in="Stripe / PayPal (check India eligibility)",
        min_payout_usd=0.0,
        crowd_score=1,
        pricing_control="full (branded academy)",
        notes="Worth turning on only when monthly net profit comfortably beats ~₹5,800/mo fixed cost.",
    ),
    PlatformRule(
        id="moodle",
        label="Moodle (Self-hosted + UPI/Razorpay)",
        tier="api_full",
        pct_fee=2.0,  # typical India gateway (Razorpay/UPI)
        fixed_usd=0.0,
        monthly_usd=10.0,  # VPS hosting estimate
        payout_rail_in="Direct Indian bank (Razorpay / UPI)",
        min_payout_usd=0.0,
        crowd_score=1,
        pricing_control="full (B2B / college seats)",
        notes="Lowest fee at scale for direct Indian bank settlement; best for bulk/college licensing.",
    ),
)


def calculate_economics(
    *,
    list_price_inr: float = 1000.0,
    discount_pct: float = 50.0,
    monthly_sales: int = 10,
    fx_usd_inr: float = 84.0,
    country: str = "IN",
) -> dict[str, Any]:
    """Compute real fee, net payout/sale, monthly profit, break-even sales, and ranked order."""
    list_p = max(1.0, float(list_price_inr))
    disc = min(99.0, max(0.0, float(discount_pct)))
    fx = max(1.0, float(fx_usd_inr))
    sales = max(0, int(monthly_sales))

    buyer_inr = round(list_p * (1.0 - disc / 100.0), 2)
    buyer_usd = round(buyer_inr / fx, 2)

    rows: list[dict[str, Any]] = []
    for r in PLATFORM_RULES:
        fee_inr = round(buyer_inr * (r.pct_fee / 100.0) + r.fixed_usd * fx, 2)
        net_per_sale_inr = round(buyer_inr - fee_inr, 2)
        net_pct = round((100.0 * net_per_sale_inr / buyer_inr) if buyer_inr > 0 else 0.0, 1)
        monthly_fixed_inr = round(r.monthly_usd * fx, 2)
        monthly_net_inr = round(net_per_sale_inr * sales - monthly_fixed_inr, 2)
        breakeven_sales = (
            int(-(-monthly_fixed_inr // net_per_sale_inr))  # ceil division
            if monthly_fixed_inr > 0 and net_per_sale_inr > 0
            else (0 if monthly_fixed_inr == 0 else 9999)
        )
        sales_to_min_payout = (
            int(-(-(r.min_payout_usd * fx) // net_per_sale_inr))
            if r.min_payout_usd > 0 and net_per_sale_inr > 0
            else 0
        )
        warnings: list[str] = []
        if country.upper() == "IN" and "PayPal only" in r.payout_rail_in:
            warnings.append("India: PayPal required (no direct bank deposit)")
        if r.fixed_usd >= 0.50 and buyer_usd > 0 and (r.fixed_usd / buyer_usd) >= 0.08:
            warnings.append(f"Fixed ${r.fixed_usd:.2f} fee eats {round(100 * r.fixed_usd / buyer_usd, 1)}% of sale price")
        if monthly_fixed_inr > 0 and monthly_net_inr < 0:
            warnings.append(f"Loses ₹{abs(monthly_net_inr):.0f}/mo at {sales} sales (need {breakeven_sales}+)")

        # Rank combining monthly net profit, built-in crowd, and zero fixed-cost safety
        score = round(monthly_net_inr / 100.0 + r.crowd_score * 8.0 + (10.0 if monthly_fixed_inr == 0 else 0.0), 1)
        rows.append({
            "id": r.id,
            "label": r.label,
            "tier": r.tier,
            "buyer_price_inr": buyer_inr,
            "fee_inr": fee_inr,
            "fee_pct_effective": round(100.0 - net_pct, 1),
            "net_per_sale_inr": net_per_sale_inr,
            "net_pct": net_pct,
            "monthly_fixed_inr": monthly_fixed_inr,
            "monthly_net_inr": monthly_net_inr,
            "breakeven_sales": breakeven_sales,
            "min_payout_usd": r.min_payout_usd,
            "sales_to_min_payout": sales_to_min_payout,
            "payout_rail": r.payout_rail_in,
            "crowd_score": r.crowd_score,
            "pricing_control": r.pricing_control,
            "notes": r.notes,
            "warnings": warnings,
            "rank_score": score,
        })

    rows.sort(key=lambda x: (-x["rank_score"], -x["net_per_sale_inr"]))
    for i, row in enumerate(rows, start=1):
        row["rank"] = i

    return {
        "country": country.upper(),
        "list_price_inr": list_p,
        "discount_pct": disc,
        "buyer_price_inr": buyer_inr,
        "buyer_price_usd": buyer_usd,
        "monthly_sales": sales,
        "fx_usd_inr": fx,
        "best_direct": max(rows, key=lambda x: x["net_per_sale_inr"])["id"],
        "best_overall": rows[0]["id"],
        "platforms": rows,
    }
