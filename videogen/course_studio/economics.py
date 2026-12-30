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
    PlatformRule(
        id="topmate_india",
        label="Topmate / Tagmango (India UPI)",
        tier="manual_india",
        pct_fee=10.0,
        fixed_usd=0.0,
        monthly_usd=0.0,
        payout_rail_in="Direct Indian bank (UPI / IMPS)",
        min_payout_usd=0.0,
        crowd_score=2,
        pricing_control="full (exact ₹ price + codes)",
        notes="Best India-native alternative to Gumroad for ₹500–₹1,000 courses — zero $0.80 fixed fee!",
    ),
    PlatformRule(
        id="payhip",
        label="Payhip (Free plan)",
        tier="manual_global",
        pct_fee=7.9,  # 5% Payhip + ~2.9% processing
        fixed_usd=0.30,
        monthly_usd=0.0,
        payout_rail_in="PayPal / Stripe (check India eligibility)",
        min_payout_usd=0.0,
        crowd_score=1,
        pricing_control="full (exact price + coupons)",
        notes="Low-cost Gumroad backup with $0/mo; manual bundle upload.",
    ),
)

# Marketplaces with non-standard royalty/application/AI rules (honest eligibility matrix)
ADDITIONAL_MARKETPLACES: tuple[dict[str, str], ...] = (
    {
        "name": "Topmate / Cosmofeed / Tagmango",
        "region": "India-native",
        "self_serve": "Yes",
        "ai_policy": "Allowed (disclose clearly)",
        "payout": "Direct UPI / Indian bank (~5–10% fee, no $0.80 hit)",
        "automation": "Manual upload from udemy/ bundle",
        "verdict": "RECOMMENDED_INDIA",
    },
    {
        "name": "Payhip",
        "region": "Global",
        "self_serve": "Yes",
        "ai_policy": "Allowed (disclose clearly)",
        "payout": "$0/mo + 5% + processor (PayPal/Stripe)",
        "automation": "Manual upload from udemy/ bundle",
        "verdict": "BACKUP_GLOBAL",
    },
    {
        "name": "Skillshare",
        "region": "Global",
        "self_serve": "Yes",
        "ai_policy": "Restricted — human narration.wav recommended",
        "payout": "Subscription royalties (per minute watched)",
        "automation": "Manual upload after human audio override",
        "verdict": "LATER_HUMAN_VOICE",
    },
    {
        "name": "Educative.io",
        "region": "Global (Devs)",
        "self_serve": "Application",
        "ai_policy": "Text & interactive code-lab focused",
        "payout": "Revenue share",
        "automation": "Repurpose storyboards into text labs",
        "verdict": "LATER_TEXT_LABS",
    },
    {
        "name": "LinkedIn Learning",
        "region": "Global (Pro)",
        "self_serve": "No (invite / apply)",
        "ai_policy": "No — human studio production required",
        "payout": "Royalties + advance (partner only)",
        "automation": "Not supported (closed platform)",
        "verdict": "SKIP",
    },
    {
        "name": "Coursera / Pluralsight / O'Reilly",
        "region": "Global (Enterprise)",
        "self_serve": "No (partner / vetted)",
        "ai_policy": "No — studio human production required",
        "payout": "Royalties (partner contract)",
        "automation": "Not supported (closed platforms)",
        "verdict": "SKIP",
    },
)


AUDIENCE_MODES = ("cold_start", "balanced", "own_audience")

_PUBLISH_HOW: dict[str, str] = {
    "udemy_coupon": "Manual Bulk Uploader from udemy/ bundle + share 97% coupon link",
    "udemy_organic": "Same Udemy listing — automatic marketplace search traffic",
    "gumroad_direct": "API auto-publish (--publish auto) once GUMROAD_* keys in .env",
    "gumroad_discover": "Same Gumroad product with Discover enabled (30% flat fee)",
    "teachable": "API auto-publish v2 (--publish auto) once TEACHABLE_* keys in .env",
    "vimeo_thinkific": "Hybrid API (vimeo first -> thinkific embed URL) via --publish auto",
    "moodle": "REST API auto-publish (--publish auto) to self-hosted Moodle + UPI/Razorpay",
    "topmate_india": "Manual upload from udemy/ bundle — India UPI settlement, no PayPal needed",
    "payhip": "Manual upload from udemy/ bundle ($0/mo + 5% + processor backup)",
}


def _audience_rank_score(
    audience_mode: str,
    crowd_score: int,
    net_per_sale_inr: float,
    monthly_net_inr: float,
    monthly_fixed_inr: float,
) -> float:
    zero_risk_bonus = 12.0 if monthly_fixed_inr == 0 else 0.0
    if audience_mode == "cold_start":
        # No existing audience: heavily favor built-in marketplace crowd + $0/mo risk
        return round(crowd_score * 22.0 + monthly_net_inr / 150.0 + net_per_sale_inr / 40.0 + zero_risk_bonus, 1)
    if audience_mode == "own_audience":
        # Strong email/YouTube/B2B audience: maximize net profit per sale & direct settlement
        return round(net_per_sale_inr / 6.0 + monthly_net_inr / 80.0 + crowd_score * 3.0 + (6.0 if monthly_fixed_inr == 0 else 0.0), 1)
    # Balanced: growing audience
    return round(monthly_net_inr / 100.0 + crowd_score * 10.0 + net_per_sale_inr / 20.0 + zero_risk_bonus, 1)


def _recommend_action(
    *,
    audience_mode: str,
    rank: int,
    crowd_score: int,
    monthly_net_inr: float,
    monthly_fixed_inr: float,
    sales: int,
    breakeven_sales: int,
) -> tuple[str, str]:
    if monthly_fixed_inr > 0 and monthly_net_inr < 0:
        return "SKIP_FOR_NOW", f"Negative profit at {sales} sales/mo (wait until {breakeven_sales}+ sales/mo)"
    if audience_mode == "cold_start" and crowd_score <= 1:
        return "PUBLISH_LATER", "Needs your own audience first; zero built-in marketplace traffic"
    if rank <= 3:
        return "PUBLISH_NOW", "Top recommended platform for your selected customer base & price"
    if monthly_fixed_inr > 0:
        return "PUBLISH_LATER", f"Profitable above {breakeven_sales} sales/mo — add after validating demand"
    return "PUBLISH_NOW", "Zero monthly cost — worth listing once primary platforms are live"


def calculate_economics(
    *,
    list_price_inr: float = 1000.0,
    discount_pct: float = 50.0,
    monthly_sales: int = 10,
    fx_usd_inr: float = 84.0,
    country: str = "IN",
    audience_mode: str = "cold_start",
) -> dict[str, Any]:
    """Compute real fee, net payout/sale, monthly profit, break-even, WHERE & HOW to publish."""
    mode = audience_mode if audience_mode in AUDIENCE_MODES else "cold_start"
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

        score = _audience_rank_score(mode, r.crowd_score, net_per_sale_inr, monthly_net_inr, monthly_fixed_inr)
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
            "publish_how": _PUBLISH_HOW.get(r.id, ""),
            "notes": r.notes,
            "warnings": warnings,
            "rank_score": score,
        })

    rows.sort(key=lambda x: (-x["rank_score"], -x["net_per_sale_inr"]))
    for i, row in enumerate(rows, start=1):
        row["rank"] = i
        decision, reason = _recommend_action(
            audience_mode=mode,
            rank=i,
            crowd_score=row["crowd_score"],
            monthly_net_inr=row["monthly_net_inr"],
            monthly_fixed_inr=row["monthly_fixed_inr"],
            sales=sales,
            breakeven_sales=row["breakeven_sales"],
        )
        row["decision"] = decision
        row["decision_reason"] = reason

    publish_now = [r["id"] for r in rows if r["decision"] == "PUBLISH_NOW"]
    return {
        "country": country.upper(),
        "audience_mode": mode,
        "list_price_inr": list_p,
        "discount_pct": disc,
        "buyer_price_inr": buyer_inr,
        "buyer_price_usd": buyer_usd,
        "monthly_sales": sales,
        "fx_usd_inr": fx,
        "best_direct": max(rows, key=lambda x: x["net_per_sale_inr"])["id"],
        "best_overall": rows[0]["id"],
        "publish_now": publish_now,
        "traffic_funnel": "youtube (auto-uploads daily 09:00 -> link viewers to your top-ranked paid checkout)",
        "additional_marketplaces": list(ADDITIONAL_MARKETPLACES),
        "platforms": rows,
    }
