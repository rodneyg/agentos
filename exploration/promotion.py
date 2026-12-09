"""Promotion requires measured evidence and a human decision after qualification."""
def qualifies(metrics):
    try:
        if float(metrics.get("verification_rate", 0)) > 0.376: return True
    except (TypeError, ValueError): pass
    return metrics.get("cpu_ram_lower") is True or metrics.get("grok_burn_lower") is True

def promotion_status(metrics):
    return "promotable for review" if qualifies(metrics) else "not promotable: no counted gain"
