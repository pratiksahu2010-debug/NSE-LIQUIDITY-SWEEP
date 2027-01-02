"""Closed 5-minute Squeeze Breakout and Volume Impulse entry engines."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import timedelta
from math import isfinite

@dataclass(frozen=True, slots=True)
class EntryCandidate:
    side: str
    engine: str
    relative_volume: float
    volume_classification: str
    quality_score: float
    details: dict[str, float | str]

def _valid(v):
    try: return v is not None and isfinite(float(v))
    except (TypeError, ValueError, OverflowError): return False

def _shape(s):
    o,h,l,c=map(float,(s.open,s.high,s.low,s.close)); span=h-l
    if span<=0 or h<max(o,c) or l>min(o,c): return None
    return abs(c-o)/span,(c-l)/span,span

def _rvol(bars, volume, n):
    if len(bars)<n: return None
    try:
        vs=[float(b[4]) for b in bars[-n:]]; cur=float(volume)
    except (TypeError,ValueError,IndexError): return None
    if not all(isfinite(x) and x>=0 for x in vs) or not isfinite(cur) or cur<0: return None
    avg=sum(vs)/n
    return cur/avg if avg>0 else None

def _choppy(s, prior, cfg):
    if not cfg.chop_filter_enabled: return False
    n=cfg.chop_lookback_bars
    if len(prior)<n-1 or not _valid(s.atr) or s.atr<=0: return True
    closes=[float(b[3]) for b in prior[-(n-1):]]+[float(s.close)]
    if not all(isfinite(x) and x>0 for x in closes): return True
    path=sum(abs(closes[i]-closes[i-1]) for i in range(1,len(closes)))
    er=abs(closes[-1]-closes[0])/path if path else 0.0
    gap=abs(float(s.ema9)-float(s.ema21))/float(s.atr)
    return er<cfg.chop_sideways_efficiency_max and gap<cfg.chop_sideways_ema_gap_atr_max

def _common(s, prior, cfg):
    if s is None or not s.ready or s.open is None: return False
    fields=(s.open,s.high,s.low,s.close,s.atr,s.vwap,s.adx,s.pdi,s.mdi,
            getattr(s,"ema9",None),getattr(s,"ema21",None),getattr(s,"ema50",None),
            getattr(s,"ema200",None),getattr(s,"bb_upper",None),getattr(s,"bb_lower",None))
    if not all(_valid(x) for x in fields) or s.atr<=0 or s.close<=0 or s.high<s.low: return False
    need=max(cfg.setup_volume_lookback,cfg.impulse_lookback_bars,cfg.chop_lookback_bars-1)
    return len(prior)>=need and not _choppy(s,prior,cfg)

def _consecutive(snaps,n):
    if len(snaps)<n: return False
    tail=snaps[-n:]
    return all((tail[i].start-tail[i-1].start)==timedelta(minutes=5)
               for i in range(1,len(tail)))

def _classify(r):
    return "very_high" if r>=2.5 else "strong" if r>=1.8 else "good" if r>=1.3 else "normal"

def _squeeze_recent(prior_snaps,cfg):
    n,recent=cfg.squeeze_min_bars,cfg.squeeze_recent_bars
    if len(prior_snaps)<n: return False
    flags=[]
    offset=max(0,len(prior_snaps)-(n+recent))
    for i in range(offset,len(prior_snaps)):
        s=prior_snaps[i]
        if not _valid(getattr(s,"bb_width",None)) or not _valid(getattr(s,"bb_mid",None)) or not s.bb_mid:
            flags.append(False); continue
        hist=[float(x.bb_width) for x in prior_snaps[:i] if _valid(getattr(x,"bb_width",None))]
        hist=hist[-cfg.squeeze_width_reference_bars:]
        if len(hist)<cfg.squeeze_width_reference_bars: flags.append(False); continue
        hist.sort(); median=hist[len(hist)//2]
        width_pct=float(s.bb_width)/float(s.bb_mid)
        flags.append(width_pct<=cfg.squeeze_width_max_pct and
                     float(s.bb_width)<=median*cfg.squeeze_width_median_ratio)
    # At least N consecutive completed squeeze bars, ending no more than RECENT bars ago.
    last=max(0,len(flags)-recent)
    for end in range(len(flags)-1,last-1,-1):
        run=0; j=end
        while j>=0 and flags[j]:
            run+=1
            if j>0 and (prior_snaps[offset+j].start-prior_snaps[offset+j-1].start)!=timedelta(minutes=5): break
            j-=1
        if run>=n: return True
    return False

def _squeeze(s,prev,prior,prior_snaps,bar,cfg):
    if not cfg.squeeze_enabled or prev is None: return None
    if cfg.squeeze_require_recent and not _squeeze_recent(prior_snaps,cfg): return None
    shape=_shape(s)
    if shape is None: return None
    body,pos,rng=shape
    r=_rvol(prior,bar[4],cfg.setup_volume_lookback)
    if r is None: return None
    side="CALL" if s.close>s.bb_upper and prev.close<=prev.bb_upper else (
         "PUT" if s.close<s.bb_lower and prev.close>=prev.bb_lower else None)
    if side is None: return None
    checks=[
      (cfg.squeeze_filter_volume,r>=cfg.squeeze_volume_multiple),
      (cfg.squeeze_filter_vwap,s.close>s.vwap if side=="CALL" else s.close<s.vwap),
      (cfg.squeeze_filter_ema200,_valid(s.ema200) and (s.close>s.ema200 if side=="CALL" else s.close<s.ema200)),
      (cfg.squeeze_filter_di,s.pdi>s.mdi if side=="CALL" else s.mdi>s.pdi),
      (cfg.squeeze_filter_close_position,pos>=.75 if side=="CALL" else pos<=.25),
      (cfg.squeeze_filter_range,rng<=cfg.setup_max_range_atr*s.atr)]
    if any(enabled and not passed for enabled,passed in checks): return None
    return EntryCandidate(side,"squeeze_breakout",r,_classify(r),min(10.0,6.0+min(r,4)*.5),
        {"rvol":round(r,3),"bb_upper":float(s.bb_upper),"bb_lower":float(s.bb_lower),"squeeze":"confirmed"})

def _impulse(s,prior,prior_snaps,bar,cfg):
    if (not cfg.volume_impulse_enabled or len(prior)<cfg.impulse_lookback_bars
            or not _consecutive(prior_snaps,cfg.impulse_lookback_bars)): return None
    shape=_shape(s)
    if shape is None: return None
    body,pos,rng=shape; n=cfg.impulse_lookback_bars
    highs=[float(b[1]) for b in prior[-n:]]; lows=[float(b[2]) for b in prior[-n:]]
    if not all(isfinite(x) for x in highs+lows): return None
    side="CALL" if s.close>max(highs) else "PUT" if s.close<min(lows) else None
    if side is None: return None
    if cfg.impulse_filter_candle and (body<cfg.impulse_min_body_ratio or
        (side=="CALL" and s.close<=s.open) or (side=="PUT" and s.close>=s.open)): return None
    r=_rvol(prior,bar[4],cfg.impulse_volume_lookback)
    if r is None or (cfg.impulse_filter_volume and r<cfg.impulse_volume_multiple): return None
    if cfg.impulse_filter_vwap and not (s.close>s.vwap if side=="CALL" else s.close<s.vwap): return None
    if cfg.impulse_filter_ema_stack:
        vals=(s.ema9,s.ema21,s.ema50)
        if not all(_valid(x) for x in vals): return None
        if not (vals[0]>vals[1]>vals[2] if side=="CALL" else vals[0]<vals[1]<vals[2]): return None
    if cfg.impulse_filter_adx:
        if not _valid(s.adx) or s.adx<=cfg.impulse_adx_min or len(prior_snaps)<3: return None
        if not _valid(prior_snaps[-3].adx) or s.adx<=prior_snaps[-3].adx: return None
    if cfg.impulse_filter_di and not (s.pdi>s.mdi if side=="CALL" else s.mdi>s.pdi): return None
    if cfg.impulse_filter_range and rng>cfg.setup_max_range_atr*s.atr: return None
    return EntryCandidate(side,"volume_impulse",r,_classify(r),min(10.0,6.0+min(r,4)*.5),
        {"rvol":round(r,3),"body_ratio":round(body,3),"breakout_lookback":n,"adx":round(float(s.adx),2)})

class EntryEngines:
    def __init__(self,cfg): self.cfg=cfg; self.stats={}
    def evaluate(self,s,prev,prior,prior_snaps,bar):
        if not self.cfg.entry_engines_enabled or not _common(s,prior,self.cfg): return None
        candidate=_squeeze(s,prev,prior,prior_snaps,bar,self.cfg)
        if candidate is None: candidate=_impulse(s,prior,prior_snaps,bar,self.cfg)
        if candidate: self.stats[candidate.engine]=self.stats.get(candidate.engine,0)+1
        return candidate
