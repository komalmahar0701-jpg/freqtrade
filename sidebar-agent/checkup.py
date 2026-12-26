"""Judges reports with fixed rules, because a small model is bad at sums."""

FEW_TRADES = 100
OLD_AD_COST = 63  # rupees per conversation in the earlier WhatsApp ads


def bot_checkup(settings: dict, profit: dict, pairs: list[dict]) -> str:
    count = profit.get("closed_trade_count") or 0
    dry = settings.get("dry_run")
    lines = [
        "पैसा: " + ("नकली (dry-run)" if dry else "असली"),
        f"रणनीति: {settings.get('strategy')}, stoploss {settings.get('stoploss')}",
        f"बंद हुए ट्रेड: {count}",
    ]
    if not count:
        return "\n".join([*lines, "नतीजा: अभी कोई ट्रेड पूरा नहीं हुआ, इसलिए कुछ कहना जल्दी है।"])
    ratio = profit.get("profit_closed_ratio") or 0
    factor = profit.get("profit_factor")  # None when there was no loss yet
    coin = settings.get("stake_currency")
    fall = abs(profit.get("max_drawdown") or 0)
    lines += [
        f"कुल मुनाफ़ा: {ratio:.2%} ({profit.get('profit_closed_coin')} {coin})",
        f"जीते हुए ट्रेड: {profit.get('winrate') or 0:.0%}",
        f"Profit factor: {'अभी घाटा नहीं हुआ' if factor is None else f'{factor:.2f}'}",
        f"सबसे बड़ी गिरावट: {fall:.1%}",
    ]
    tips = []
    if ratio <= 0 or (factor is not None and factor < 1):
        tips.append(
            "बॉट घाटे में है। पैसा न बढ़ाएँ।" + ("" if dry else " असली पैसे से रोककर dry-run पर लाएँ।")
        )
    elif factor is not None and factor < 1.3:
        tips.append("मुनाफ़ा बहुत पतला है। थोड़ा बाज़ार बदलते ही घाटा हो सकता है।")
    if count < FEW_TRADES:
        tips.append(f"{FEW_TRADES} से कम ट्रेड हैं, यह किस्मत भी हो सकती है। अभी भरोसा न करें।")
    if fall > 0.2:
        tips.append("गिरावट 20% से ज़्यादा है। हर ट्रेड का पैसा या एक साथ खुले ट्रेड घटाएँ।")
    if (settings.get("stoploss") or 0) < -0.15:
        tips.append("Stoploss 15% से ढीला है, एक ट्रेड में बड़ा नुकसान हो सकता है।")
    if settings.get("trading_mode") == "futures":
        tips.append("Futures में पैसा जल्दी डूब सकता है।")
    losers = [p for p in pairs if (p.get("profit_abs") or 0) < 0 and (p.get("count") or 0) >= 5]
    if losers:
        worst = min(losers, key=lambda p: p["profit_abs"])
        tips.append(
            f"सबसे ज़्यादा घाटा {worst['pair']} में है ({worst['profit_abs']:.2f}, "
            f"{worst['count']} ट्रेड)। हटाने से पहले पुराने भाव पर जाँचें।"
        )
    if not tips:
        tips.append("अभी कोई बड़ी कमी नहीं दिखी। कुछ न बदलें, देखते रहें। आगे की गारंटी नहीं है।")
    return "\n".join([*lines, "टिप्स:", *(f"- {tip}" for tip in tips)])


def ad_checkup(spend: float, conversations: int, deals: int | None = None) -> str:
    lines = [f"खर्च ₹{spend:,.0f}, बातचीत {conversations}"]
    if conversations:
        cost = spend / conversations
        lines.append(f"एक बातचीत ₹{cost:.0f} की (पुरानी ऐड: ₹{OLD_AD_COST})")
    if conversations < 10 and spend < 10 * OLD_AD_COST:
        tip = "अभी कुछ कहना जल्दी है। ऐड न बदलें।"
    elif not conversations:
        tip = "खर्च हो रहा है पर बातचीत नहीं आई। ऐड का मैसेज बटन और Message requests जाँचें।"
    elif cost > 1.5 * OLD_AD_COST:
        tip = "बातचीत महँगी है। बजट न बढ़ाएँ, नई फ़ोटो या वीडियो और पहली लाइन आज़माएँ।"
    elif cost < 0.8 * OLD_AD_COST:
        tip = "बातचीत सस्ती है। बजट बढ़ाने से पहले देखें कि लोग प्लॉट देखने आ रहे हैं।"
    else:
        tip = "खर्च पहले जैसा ही है। ऐड चलने दें, जवाब जल्दी दें।"
    lines.append(f"टिप: {tip}")
    if deals:
        lines.append(f"एक सौदे पर ऐड का खर्च: ₹{spend / deals:,.0f}")
    elif deals == 0 and conversations >= 50:
        lines.append("टिप: बातचीत बहुत है पर सौदा नहीं। दिक्कत ऐड में नहीं, जवाब और कॉल में ढूँढें।")
    return "\n".join(lines)
