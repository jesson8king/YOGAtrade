"""
评分过滤器 v1.1
- 默认阈值调整为更实用的值
- 添加排序功能
"""
from functools import wraps
from institutional_scorer import get_composite_score, batch_score

def require_score(min_score: float = -50, min_grade: str = "F", exclude_flags: list = None):
    """
    装饰器: 过滤低评分标的
    
    参数:
        min_score: 最低综合评分 (默认-50，即只排除极差的)
        min_grade: 最低评级 (默认F，即几乎不过滤)
        exclude_flags: 排除含有这些标记的股票
    """
    grade_order = {"A": 5, "B": 4, "C": 3, "D": 2, "F": 1, "?": 0}
    exclude_flags = exclude_flags or []
    
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            candidates = func(*args, **kwargs)
            if not candidates:
                return []
            
            scores = batch_score(candidates)
            
            filtered = []
            for sym in candidates:
                result = scores.get(sym, {})
                score = result.get("score", 0)
                grade = result.get("grade", "?")
                flags = result.get("flags", [])
                
                if score < min_score:
                    continue
                if grade_order.get(grade, 0) < grade_order.get(min_grade, 0):
                    continue
                if any(ef in str(flags) for ef in exclude_flags):
                    continue
                
                filtered.append(sym)
            
            return filtered
        return wrapper
    return decorator


def filter_by_score(symbols: list, min_score: float = -100, exclude_unlock: bool = True, 
                    sort_by_score: bool = True) -> list:
    """
    函数式过滤
    
    参数:
        min_score: 最低分数 (默认-100，不过滤)
        exclude_unlock: 排除30日内有大额解禁的 (默认True)
        sort_by_score: 按评分降序排列 (默认True)
    """
    if not symbols:
        return []
    
    scores = batch_score(symbols)
    
    filtered = []
    for sym in symbols:
        result = scores.get(sym, {})
        score = result.get("score", 0)
        
        if score < min_score:
            continue
        
        if exclude_unlock and result.get("components", {}).get("unlock", {}).get("risky"):
            continue
        
        filtered.append((sym, score))
    
    if sort_by_score:
        filtered.sort(key=lambda x: x[1], reverse=True)
    
    return [s[0] for s in filtered]


def rank_by_score(symbols: list, top_n: int = None) -> list:
    """
    按评分排序，返回前N个
    返回: [(symbol, score, grade, flags), ...]
    """
    if not symbols:
        return []
    
    scores = batch_score(symbols)
    
    ranked = []
    for sym in symbols:
        r = scores.get(sym, {})
        ranked.append((sym, r.get("score", 0), r.get("grade", "?"), r.get("flags", [])))
    
    ranked.sort(key=lambda x: x[1], reverse=True)
    
    if top_n:
        ranked = ranked[:top_n]
    
    return ranked


def get_score_report(symbols: list) -> str:
    """格式化评分报告"""
    ranked = rank_by_score(symbols)
    
    lines = ["股票      评分   评级  标记"]
    lines.append("-" * 50)
    
    for sym, score, grade, flags in ranked:
        flags_str = ", ".join(flags) if flags else "-"
        lines.append(f"{sym}  {score:>6.1f}    {grade}   {flags_str}")
    
    return "\n".join(lines)

