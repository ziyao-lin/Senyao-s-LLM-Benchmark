from __future__ import annotations

import asyncio
import hashlib
import re
import statistics
import uuid
from datetime import datetime
from typing import Iterable

from sqlalchemy.orm import Session

from backend.app.adapters.openai_compatible import StreamCallResult, stream_chat_completion
from backend.app.db import SessionLocal
from backend.app.models import LLMModel, Provider, SpeedRun, SpeedSample
from backend.app.security.crypto import decrypt_secret


SPEED_PROMPT_VERSION = "standard-v2"
SPEED_PROMPT_TEXT = (
    "请严格逐字复制下方正文。只输出正文内容，不要添加标题、解释、序号、Markdown 标记或额外引号。必须从“清晨六点四十分”开始，到“未完成事项。”结束。保留原文中的段落、数字、空格、引号、冒号、百分号、破折号和全部标点。\n\n"
    "清晨六点四十分，城市东侧的气象站完成当天第一次观测。值班人员记录气温、湿度、风向、风速和能见度，并把仪器编号与校准日期一并写入表格。当天没有降雨，云层从西北方向缓慢移动，河面附近有轻雾。按照规定，任何异常读数都要先复测，再与前一小时数据比较，最后交给另一名人员复核。这样做的目的不是追求漂亮的曲线，而是保证每一个数字都能找到来源。\n\n"
    "七点半，社区服务中心打开大厅。前台先检查门禁、电源、饮水机和急救箱，随后在公告栏更新本周安排。周一办理居住证明，周二提供旧物维修咨询，周三组织儿童阅读，周四开设手机使用辅导，周五收集居民对道路、照明和噪声的意见。公告使用普通语言，时间写成“09:00—11:30”这样的统一格式；临时调整必须注明原因、联系人和新的截止时间。\n\n"
    "上午的第一项工作是整理纸质档案。工作人员按照年份、类别和编号排序，先移除重复副本，再扫描清晰页面。文件名包含日期、主题和序号，例如“2026-08-30-道路照明-014”。如果原件缺页、字迹模糊或印章无法辨认，系统不会自动猜测，而是把状态标记为“待核验”，并保留扫描图像。每完成二十份文件，工作人员暂停一次，检查存储空间、网络连接和备份队列，避免小问题累积成大范围返工。\n\n"
    "十点十五分，维修小组收到一条关于公共饮水机的报告。报告称出水速度变慢，但没有异味，指示灯也保持绿色。工程师先关闭电源，确认没有漏水，再拆下滤芯检查压力。测试结果显示进水管内有少量沉积物，清理后流量恢复正常。维修记录列出四项信息：发现时间、处理步骤、使用部件和复查结论。若设备需要更换，记录还必须写明预算上限；若暂时无需更换，则说明下一次检查日期。\n\n"
    "午后，数据小组召开短会，讨论一份关于公共空间使用情况的月报。主持人要求成员把事实、推断和建议分成三栏，不把相关关系直接写成因果关系。表格显示，八月份共有 1,284 人次使用自习室，其中工作日占 63%，周末占 37%。这个数字只能说明到访次数，不能单独证明空间改善了学习效果。为减少误读，报告同时列出统计口径、缺失记录数量、重复登记规则和可能影响结果的节假日因素。\n\n"
    "会议还审查了三项待办事项。第一项是给东门增加遮雨棚，负责人需要在九月五日前提交两份报价，并说明施工期间的安全措施。第二项是调整夜间照明的开启时间，试运行周期定为十四天，期间每天记录能耗和投诉。第三项是更新失物招领流程，所有物品先拍照、编号、登记地点，再放入上锁柜中。失主领取时需要核对描述，但工作人员不应在公告中公开完整的个人联系方式。\n\n"
    "下午四点，志愿者培训开始。培训材料提醒大家，面对居民提问时要先确认问题，再说明已知事实；无法立即回答的内容应记录下来，承诺一个可追踪的回复时间，而不是随口给出结论。涉及个人信息的纸张不得放在公共桌面，含有电话号码的清单使用后要及时归档。遇到争议时，工作人员保持中立，不评价当事人的动机，只描述观察到的行为、已经采取的措施和仍然存在的风险。\n\n"
    "傍晚五点二十分，系统管理员执行例行检查。他依次确认数据库连接、磁盘容量、备份时间、日志增长速度和外部接口状态。检查结果为：数据库可读写，剩余空间 78%，最近备份完成于 17:05，日志没有连续错误，接口响应时间处于设定范围内。管理员没有删除旧日志，因为保留期限尚未结束；也没有直接重启服务，因为当前没有证据表明重启能够解决问题。所有操作都写入变更记录，包含操作者、时间、理由和回滚方式。\n\n"
    "晚上，服务中心进行一天的交接。白班人员报告三件已完成事项、两件待跟进事项和一项需要主管确认的决定。夜班人员逐项复述，确认钥匙、设备和纸质文件的位置。交接完成后，双方在值班表上签名，系统自动生成时间戳。若双方记录不一致，应立即停下来核对原始资料，不能依靠记忆补齐。当天最后一条记录写道：公共区域已巡查，门窗已关闭，未发现新的安全隐患，明日上午继续处理未完成事项。"
)
SPEED_PROMPT_TARGET = SPEED_PROMPT_TEXT.split("\n\n", 1)[1]
SPEED_PROMPT_HASH = hashlib.sha256(SPEED_PROMPT_TEXT.encode("utf-8")).hexdigest()
TERMINAL_SAMPLE_STATUSES = {"valid", "incomplete", "invalid", "error", "cancelled"}
_LEGACY_HTTP_ERROR = re.compile(r"(?:Client|Server) error '([45][0-9]{2})\b")


def _error_code_from_exception(exc: Exception) -> str:
    """Keep upstream HTTP failures distinguishable from transport failures."""
    response = getattr(exc, "response", None)
    status_code = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    if isinstance(status_code, int) and 400 <= status_code <= 599:
        return f"upstream_{status_code}"
    return "stream_request_failed"


def _sample_error_code(sample: SpeedSample) -> str:
    """Normalize old generic errors so historical runs get accurate row labels."""
    code = sample.error_code or ""
    if code != "stream_request_failed":
        return code
    match = _LEGACY_HTTP_ERROR.search(sample.error or "")
    return f"upstream_{match.group(1)}" if match else code


def _http_status_from_exception(exc: Exception) -> int | None:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _error_message_from_exception(exc: Exception) -> str:
    message = str(exc).strip() or "流式请求失败"
    return " ".join(message.split())[:1000]


def _row_status(model_samples: list[SpeedSample], valid_count: int) -> str:
    if any(sample.status == "running" for sample in model_samples):
        return "running"
    if any(sample.status == "pending" for sample in model_samples):
        return "pending"
    if valid_count == len(model_samples):
        return "valid"
    if valid_count > 0:
        return "mixed"
    error_codes = {_sample_error_code(sample) for sample in model_samples}
    if error_codes == {"upstream_401"}:
        return "unavailable"
    if error_codes == {"upstream_403"}:
        return "forbidden"
    if error_codes == {"upstream_422"}:
        return "incompatible"
    if error_codes == {"upstream_429"}:
        return "rate_limited"
    if error_codes <= {"upstream_502", "upstream_503", "upstream_504"} and error_codes:
        return "upstream_unavailable"
    if error_codes and all(code.startswith("upstream_") for code in error_codes):
        return "upstream_error"
    if error_codes == {"incomplete_output"}:
        return "incomplete"
    if error_codes and error_codes <= {"content_mismatch", "empty_output"}:
        return "invalid"
    return "error"


def expected_text(prompt_text: str) -> str:
    parts = prompt_text.split("\n\n", 1)
    return parts[1] if len(parts) == 2 else prompt_text


def _metric(values: Iterable[float | None]) -> dict | None:
    numbers = [float(value) for value in values if value is not None]
    if not numbers:
        return None
    ordered = sorted(numbers)
    return {
        "mean": round(statistics.fmean(numbers), 4),
        "p50": round(statistics.median(ordered), 4),
        "min": round(ordered[0], 4),
        "max": round(ordered[-1], 4),
        "stddev": round(statistics.pstdev(numbers), 4) if len(numbers) > 1 else 0.0,
    }


def _sample_payload(sample: SpeedSample) -> dict:
    return {
        "id": sample.id,
        "model_id": sample.model_id,
        "repetition": sample.repetition,
        "status": sample.status,
        "error_code": _sample_error_code(sample),
        "error": sample.error,
        "http_status": sample.http_status,
        "upstream_error_type": sample.upstream_error_type,
        "upstream_error_code": sample.upstream_error_code,
        "upstream_request_id": sample.upstream_request_id,
        "output_chars": sample.output_chars,
        "expected_chars": sample.expected_chars,
        "completion_tokens": sample.completion_tokens,
        "prompt_tokens": sample.prompt_tokens,
        "ttft": sample.ttft,
        "generation_time": sample.generation_time,
        "total_time": sample.total_time,
        "chars_per_second": sample.chars_per_second,
        "tokens_per_second": sample.tokens_per_second,
        "finish_reason": sample.finish_reason,
        "attempt_count": sample.attempt_count,
        "started_at": sample.started_at,
        "finished_at": sample.finished_at,
    }


def _row_summary(session: Session, model: LLMModel | None, model_samples: list[SpeedSample], *, model_scope: bool) -> dict:
    valid = [sample for sample in model_samples if sample.status == "valid"]
    completed = [sample for sample in model_samples if sample.status in TERMINAL_SAMPLE_STATUSES]
    tokens = [sample for sample in valid if sample.tokens_per_second is not None]
    output_chars = sum(min(sample.output_chars or 0, sample.expected_chars or 0) for sample in model_samples)
    expected_chars = sum(sample.expected_chars or 0 for sample in model_samples)
    provider = session.get(Provider, model.provider_id) if model else None
    status = _row_status(model_samples, len(valid)) if model_samples else "no_snapshot"
    return {
        "row_key": f"provider:{provider.id}" if model_scope and provider else f"model:{model.id if model else 'unknown'}",
        "model_id": model.id if model else 0,
        "provider_id": provider.id if provider else None,
        "provider_name": provider.name if provider else "",
        "model": provider.name if model_scope and provider else (model.display_name if model else "未知模型"),
        "model_api_id": model.model_id if model else "",
        "status": status,
        "sample_count": len(model_samples),
        "completed_count": len(completed),
        "valid_count": len(valid),
        "completion_rate": round(output_chars / expected_chars, 4) if expected_chars else 0.0,
        "ttft": _metric(sample.ttft for sample in valid),
        "generation_time": _metric(sample.generation_time for sample in valid),
        "total_time": _metric(sample.total_time for sample in valid),
        "chars_per_second": _metric(sample.chars_per_second for sample in valid),
        "tokens_per_second": _metric(sample.tokens_per_second for sample in tokens),
        "samples": [_sample_payload(sample) for sample in model_samples],
    }


def _sort_and_rank(rows: list[dict]) -> list[dict]:
    rows.sort(key=lambda row: (-(row["chars_per_second"] or {}).get("mean", -1), row["model"]))
    for index, row in enumerate((row for row in rows if row["valid_count"]), start=1):
        row["rank"] = index
    return rows


def _run_payload(session: Session, run: SpeedRun, rows: list[dict], samples: list[SpeedSample], *, source: str = "live") -> dict:
    provider = session.get(Provider, run.provider_id) if run.provider_id else None
    terminal = sum(sample.status in TERMINAL_SAMPLE_STATUSES for sample in samples)
    return {
        "id": run.id,
        "run_id": run.run_id,
        "provider_id": run.provider_id,
        "provider_name": provider.name if provider else ("多渠道对比" if run.scope_type == "model" else ""),
        "scope_type": run.scope_type or "provider",
        "target_model_key": run.target_model_key,
        "source": source,
        "prompt_version": run.prompt_version,
        "prompt_hash": run.prompt_hash,
        "repeats": run.repeats,
        "max_tokens": run.max_tokens,
        "concurrency": getattr(run, "concurrency", 1) or 1,
        "status": run.status,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "created_at": run.created_at,
        "progress": {"total": len(samples), "completed": terminal, "percent": round(terminal * 100 / len(samples), 1) if samples else 0.0},
        "rows": _sort_and_rank(rows),
    }


def summarize_run(session: Session, run: SpeedRun) -> dict:
    samples = session.query(SpeedSample).filter(SpeedSample.run_id == run.run_id).order_by(SpeedSample.id).all()
    model_ids = {sample.model_id for sample in samples}
    models = {model.id: model for model in session.query(LLMModel).filter(LLMModel.id.in_(model_ids)).all()} if model_ids else {}
    grouped: dict[int, list[SpeedSample]] = {}
    for sample in samples:
        grouped.setdefault(sample.model_id, []).append(sample)
    rows = [_row_summary(session, models.get(model_id), model_samples, model_scope=run.scope_type == "model") for model_id, model_samples in grouped.items()]
    return _run_payload(session, run, rows, samples)


def create_speed_run(session: Session, provider_id: int | None, repeats: int, max_tokens: int = 4096, *, concurrency: int = 1, scope_type: str = "provider", target_model_key: str | None = None, provider_ids: list[int] | None = None) -> SpeedRun:
    max_tokens = 4096
    if concurrency < 1 or concurrency > 16:
        raise ValueError("并发度必须在 1 到 16 之间")
    if scope_type not in {"provider", "model"}:
        raise ValueError("测速范围不受支持")
    if scope_type == "provider":
        provider = session.get(Provider, provider_id) if provider_id is not None else None
        if not provider:
            raise ValueError("提供商不存在")
        if not provider.enabled:
            raise ValueError("提供商未启用")
        models = session.query(LLMModel).filter(LLMModel.provider_id == provider.id, LLMModel.enabled.is_(True)).order_by(LLMModel.id).all()
    else:
        if not target_model_key:
            raise ValueError("按模型测速需要选择 model_id")
        selected = set(provider_ids or [])
        query = session.query(LLMModel).join(Provider).filter(
            LLMModel.model_id == target_model_key,
            LLMModel.enabled.is_(True),
            Provider.enabled.is_(True),
        )
        if selected:
            query = query.filter(LLMModel.provider_id.in_(selected))
        models = query.order_by(LLMModel.id).all()
    if not models:
        raise ValueError("没有可测速的已启用模型")
    run = SpeedRun(
        run_id=uuid.uuid4().hex[:16],
        provider_id=provider_id if scope_type == "provider" else None,
        scope_type=scope_type,
        target_model_key=target_model_key if scope_type == "model" else None,
        prompt_version=SPEED_PROMPT_VERSION,
        prompt_hash=SPEED_PROMPT_HASH,
        prompt_text=SPEED_PROMPT_TEXT,
        repeats=repeats,
        max_tokens=4096,
        concurrency=concurrency,
        status="pending",
    )
    session.add(run)
    session.flush()
    model_count = len(models)
    for repetition in range(1, repeats + 1):
        offset = (repetition - 1) % model_count
        ordered = models[offset:] + models[:offset]
        for model in ordered:
            session.add(
                SpeedSample(
                    run_id=run.run_id,
                    model_id=model.id,
                    repetition=repetition,
                    status="pending",
                    expected_chars=len(SPEED_PROMPT_TARGET),
                )
            )
    session.commit()
    session.refresh(run)
    return run


def _apply_result(sample: SpeedSample, result: StreamCallResult, expected: str) -> None:
    text = result.text.strip()
    sample.response_text = result.text
    sample.output_chars = len(text)
    sample.completion_tokens = result.completion_tokens
    sample.prompt_tokens = result.prompt_tokens
    sample.ttft = result.ttft
    sample.generation_time = result.generation_time
    sample.total_time = result.total_time
    sample.chars_per_second = round((len(text) / result.generation_time), 6) if result.generation_time and result.generation_time > 0 else None
    sample.tokens_per_second = result.tokens_per_second
    sample.finish_reason = result.finish_reason or ""
    if text == expected:
        sample.status = "valid"
    elif text and expected.startswith(text):
        sample.status = "incomplete"
        sample.error_code = "incomplete_output"
        sample.error = "输出是标准文本的前缀，但未完整生成"
    elif text:
        sample.status = "invalid"
        sample.error_code = "content_mismatch"
        sample.error = "输出与标准文本不一致"
    else:
        sample.status = "invalid"
        sample.error_code = "empty_output"
        sample.error = "流式响应没有可见文本"


async def _run_sample(session: Session, run: SpeedRun, sample: SpeedSample, provider: Provider, model: LLMModel, api_key: str) -> None:
    session.refresh(run)
    session.refresh(sample)
    if run.status == "cancelled" or sample.status == "cancelled":
        if sample.status != "cancelled":
            sample.status = "cancelled"
            sample.error_code = "cancelled"
            sample.error = "用户停止测速"
            sample.finished_at = datetime.utcnow()
            session.commit()
        return
    sample.status = "running"
    sample.started_at = datetime.utcnow()
    session.commit()
    for attempt in range(1, 3):
        sample.attempt_count = attempt
        session.commit()
        try:
            result = await stream_chat_completion(
                provider.api_base,
                api_key,
                model.model_id,
                run.prompt_text,
                temperature=0.0,
                max_tokens=run.max_tokens,
            )
            session.refresh(run)
            if run.status == "cancelled":
                session.refresh(sample)
                return
            _apply_result(sample, result, expected_text(run.prompt_text))
            break
        except (asyncio.CancelledError, KeyboardInterrupt):
            raise
        except Exception as exc:
            session.refresh(run)
            if run.status == "cancelled":
                session.refresh(sample)
                return
            if attempt == 2:
                sample.status = "error"
                sample.error_code = _error_code_from_exception(exc)
                sample.error = _error_message_from_exception(exc)
                sample.http_status = _http_status_from_exception(exc)
                sample.upstream_error_type = str(getattr(exc, "error_type", "") or "")[:120]
                sample.upstream_error_code = str(getattr(exc, "error_code", "") or "")[:120]
                sample.upstream_request_id = str(getattr(exc, "request_id", "") or "")[:160]
    sample.finished_at = datetime.utcnow()
    session.commit()


async def _run_sample_task(run_id: str, sample_id: int, provider_id: int, model_id: int, api_key: str) -> None:
    session = SessionLocal()
    try:
        run = session.query(SpeedRun).filter(SpeedRun.run_id == run_id).first()
        sample = session.get(SpeedSample, sample_id)
        provider = session.get(Provider, provider_id)
        model = session.get(LLMModel, model_id)
        if not run or not sample or not provider or not model:
            return
        await _run_sample(session, run, sample, provider, model, api_key)
    finally:
        session.close()


async def run_speed_run(run_id: str) -> None:
    session = SessionLocal()
    try:
        run = session.query(SpeedRun).filter(SpeedRun.run_id == run_id).first()
        if not run or run.status == "cancelled":
            return
        samples = session.query(SpeedSample).filter(SpeedSample.run_id == run_id).order_by(SpeedSample.repetition, SpeedSample.id).all()
        model_ids = {sample.model_id for sample in samples}
        models = {model.id: model for model in session.query(LLMModel).filter(LLMModel.id.in_(model_ids)).all()}
        provider_ids = {model.provider_id for model in models.values()}
        providers = {provider.id: provider for provider in session.query(Provider).filter(Provider.id.in_(provider_ids)).all()}
        api_keys = {provider_id: decrypt_secret(provider.encrypted_api_key) for provider_id, provider in providers.items()}
        run.status = "running"
        run.started_at = run.started_at or datetime.utcnow()
        session.commit()
        repetitions: dict[int, list[SpeedSample]] = {}
        for sample in samples:
            repetitions.setdefault(sample.repetition, []).append(sample)
        for repetition in sorted(repetitions):
            session.refresh(run)
            if run.status == "cancelled":
                break
            semaphore = asyncio.Semaphore(max(1, min(run.concurrency or 1, 16)))

            async def worker(sample: SpeedSample):
                model = models.get(sample.model_id)
                if not model or model.provider_id not in api_keys:
                    local = SessionLocal()
                    try:
                        missing = local.get(SpeedSample, sample.id)
                        if missing:
                            missing.status = "error"
                            missing.error_code = "model_not_found"
                            missing.error = "模型或提供商记录不存在"
                            missing.finished_at = datetime.utcnow()
                            local.commit()
                    finally:
                        local.close()
                    return
                async with semaphore:
                    await _run_sample_task(run_id, sample.id, model.provider_id, model.id, api_keys[model.provider_id])

            await asyncio.gather(*(worker(sample) for sample in repetitions[repetition]))
        session.refresh(run)
        if run.status != "cancelled":
            run.status = "completed"
            run.finished_at = datetime.utcnow()
            session.commit()
    except Exception as exc:
        run = session.query(SpeedRun).filter(SpeedRun.run_id == run_id).first()
        if run and run.status != "cancelled":
            run.status = "failed"
            run.finished_at = datetime.utcnow()
            now = datetime.utcnow()
            for sample in session.query(SpeedSample).filter(SpeedSample.run_id == run_id, SpeedSample.status.in_(["pending", "running"])).all():
                sample.status = "error"
                sample.error_code = "run_failed"
                sample.error = str(exc)[:1000]
                sample.finished_at = now
            session.commit()
    finally:
        session.close()


def list_model_groups(session: Session) -> list[dict]:
    models = session.query(LLMModel).join(Provider).filter(LLMModel.enabled.is_(True), Provider.enabled.is_(True)).order_by(LLMModel.model_id, Provider.name).all()
    groups: dict[str, dict] = {}
    for model in models:
        group = groups.setdefault(model.model_id, {"model_id": model.model_id, "display_name": model.display_name, "providers": []})
        group["providers"].append({"id": model.provider_id, "name": model.provider.name, "model_record_id": model.id, "display_name": model.display_name})
    return list(groups.values())


def _compatible_run(run: SpeedRun, concurrency: int) -> bool:
    return (
        run.status == "completed"
        and run.prompt_hash == SPEED_PROMPT_HASH
        and run.max_tokens == 4096
        and (getattr(run, "concurrency", 1) or 1) == concurrency
    )


def model_snapshot(session: Session, target_model_key: str, concurrency: int, provider_ids: list[int] | None = None) -> dict:
    groups = {group["model_id"]: group for group in list_model_groups(session)}
    group = groups.get(target_model_key)
    if not group:
        raise ValueError("没有找到可用的 model_id")
    selected = set(provider_ids or [])
    offerings = [item for item in group["providers"] if not selected or item["id"] in selected]
    rows: list[dict] = []
    snapshot_samples: list[SpeedSample] = []
    latest_dates: list[datetime] = []
    for offering in offerings:
        model = session.get(LLMModel, offering["model_record_id"])
        candidates = session.query(SpeedRun).filter(SpeedRun.status == "completed", SpeedRun.prompt_hash == SPEED_PROMPT_HASH, SpeedRun.max_tokens == 4096).order_by(SpeedRun.id.desc()).all()
        chosen: SpeedRun | None = None
        chosen_samples: list[SpeedSample] = []
        for candidate in candidates:
            if not _compatible_run(candidate, concurrency):
                continue
            if candidate.scope_type == "provider" and candidate.provider_id != model.provider_id:
                continue
            if candidate.scope_type == "model" and candidate.target_model_key != target_model_key:
                continue
            candidate_samples = session.query(SpeedSample).filter(SpeedSample.run_id == candidate.run_id, SpeedSample.model_id == model.id, SpeedSample.status.in_(TERMINAL_SAMPLE_STATUSES)).order_by(SpeedSample.id).all()
            if candidate_samples:
                chosen, chosen_samples = candidate, candidate_samples
                break
        rows.append(_row_summary(session, model, chosen_samples, model_scope=True))
        snapshot_samples.extend(chosen_samples)
        if chosen and (chosen.finished_at or chosen.created_at):
            latest_dates.append(chosen.finished_at or chosen.created_at)
    latest = max(latest_dates) if latest_dates else None
    snapshot = SpeedRun(
        id=0,
        run_id=f"snapshot:{hashlib.sha256(f'{target_model_key}:{concurrency}:{latest}'.encode()).hexdigest()[:16]}",
        provider_id=None,
        scope_type="model",
        target_model_key=target_model_key,
        prompt_version=SPEED_PROMPT_VERSION,
        prompt_hash=SPEED_PROMPT_HASH,
        prompt_text=SPEED_PROMPT_TEXT,
        repeats=max((len(row["samples"]) for row in rows), default=1),
        max_tokens=4096,
        concurrency=concurrency,
        status="completed" if snapshot_samples else "pending",
        started_at=None,
        finished_at=latest,
        created_at=latest,
        updated_at=latest,
    )
    return _run_payload(session, snapshot, rows, snapshot_samples, source="historical")
