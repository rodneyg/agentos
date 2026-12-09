"""Shared offline-friendly fetch interface."""
def fetch_json(fetcher, url):
    if fetcher is None: raise ValueError("fetcher is required")
    result=fetcher(url)
    if not isinstance(result, (dict,list)): raise ValueError("fetcher must return parsed JSON")
    return result
