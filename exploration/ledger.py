"""Locked, isolated record of parallel bets."""
from __future__ import annotations
import fcntl, json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from .isolation import assert_write_path

class LedgerError(ValueError): pass


def _read(path):
    if not path.exists(): return {"bets": []}
    try: data=json.loads(path.read_text())
    except Exception as exc: raise LedgerError("ledger unreadable") from exc
    if not isinstance(data, dict) or not isinstance(data.get("bets"), list): raise LedgerError("ledger schema invalid")
    return data


def _week(dt): return dt.isocalendar()[:2]

class Ledger:
    def __init__(self, exploration_dir):
        self.root=Path(exploration_dir).resolve()
        self.path=self.root/"ledger.json"
        self.lock=self.root/"ledger.lock"
    def _mutate(self, fn):
        self.root.mkdir(parents=True, exist_ok=True)
        assert_write_path(self.path, self.root)
        with open(self.lock,"a+") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            data=_read(self.path); result=fn(data)
            temp=self.root/".ledger.tmp"
            assert_write_path(temp,self.root)
            temp.write_text(json.dumps(data,indent=2,sort_keys=True)+"\n")
            temp.replace(self.path)
            return result
    def add_bet(self, bet, *, now=None):
        now=now or datetime.now(timezone.utc)
        def apply(data):
            active=[b for b in data["bets"] if b.get("status")=="active" and _week(datetime.fromisoformat(b["created_at"]))==_week(now)]
            if len(active)>=2: raise LedgerError("weekly active bet cap reached")
            item=dict(bet); item.setdefault("created_at",now.isoformat()); item.setdefault("status","active"); item.setdefault("proof",[])
            data["bets"].append(item); return item
        return self._mutate(apply)
    def close_stale(self, *, now=None):
        now=now or datetime.now(timezone.utc)
        def apply(data):
            closed=[]
            for b in data["bets"]:
                created=datetime.fromisoformat(b["created_at"])
                if b.get("status")=="active" and not b.get("proof") and now-created>=timedelta(days=14):
                    b["status"]="closed"; b["closed_at"]=now.isoformat(); closed.append(b)
            return closed
        return self._mutate(apply)
