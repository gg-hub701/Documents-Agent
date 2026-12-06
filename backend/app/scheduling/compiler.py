"""Deterministic Plan Compiler: ``Intent`` -> validated Job DAG.

The compiler never asks a model for a plan. It maps the structured intent onto
the rules in ``Design.md`` 5.4 so the same intent always yields the same plan,
the same job ids and the same artifact slots.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from pydantic import JsonValue

from app.agent.intent import ConversionTarget, Intent, IntentOutput, IntentStep
from app.agent.roles import FileProfile
from app.api.errors import ErrorCode
from app.api.schemas.tasks import JobType, TaskKind
from app.api.schemas.uploads import FileRole, SupportedFormat
from app.scheduling.capabilities import (
    COMPOSE_TOOL,
    CONVERT_TOOL,
    EDIT_TOOL,
    GENERATE_TOOL,
    READ_TOOL,
    TEMPLATE_TOOL,
    CapabilityDirectory,
)
from app.scheduling.errors import ClarificationRequired, PlanValidationError
from app.scheduling.generation import (
    GenerationSpec,
    parse_generation_spec,
    spec_payload,
)
from app.scheduling.plan import (
    JobDag,
    PlanInputRef,
    PlanJob,
    PlanLimits,
    PlanOperation,
    PlanOutput,
)
from app.scheduling.validation import ValidatedPlan, validate_plan

# Design 5.4 item 6: PDF is always produced by a follow-up conversion job.
DIRECT_GENERATION_FORMATS = frozenset(
    {
        SupportedFormat.DOCX,
        SupportedFormat.XLSX,
        SupportedFormat.PPTX,
        SupportedFormat.MD,
        SupportedFormat.TXT,
        SupportedFormat.CSV,
    },
)
PDF_SPLIT_SOURCE = SupportedFormat.DOCX
_EXCEL_RECALCULATION_OPERATIONS = frozenset(
    {
        "excel.recalculate",
        "excel.formula_recalculate",
        "excel.calculate",
    },
)

_DEFAULT_VERIFICATION: dict[JobType, tuple[str, ...]] = {
    JobType.READ: ("回答必须包含来源定位",),
    JobType.EDIT: ("产物可重新打开", "未要求修改的对象保持不变"),
    JobType.CONVERT: ("产物可重新打开", "转换对与源产物哈希一致"),
    JobType.TEMPLATE_GENERATE: ("产物无未解析占位符", "原模板保持不变"),
    JobType.GENERATE_FROM_SCRATCH: ("产物可重新打开", "必需结构存在"),
    JobType.IMAGE_COMPOSE: ("结果组顺序与输入顺序一致",),
}


@dataclass(frozen=True, slots=True)
class CompileInput:
    """Everything the compiler is allowed to look at."""

    intent: Intent
    files: tuple[FileProfile, ...]
    roles: Mapping[UUID, FileRole]
    base_files: tuple[FileProfile, ...] = ()


class PlanCompiler:
    def __init__(
        self,
        *,
        capabilities: CapabilityDirectory,
        limits: PlanLimits | None = None,
    ) -> None:
        self._capabilities = capabilities
        self._limits = limits or PlanLimits()

    def compile(self, request: CompileInput) -> ValidatedPlan:
        intent = request.intent
        if intent.clarification.required:
            raise ClarificationRequired(
                intent.clarification.question or "任务需要用户补充信息",
                details={
                    "options": [
                        answer.model_dump(mode="json")
                        for answer in intent.clarification.suggested_answers
                    ],
                },
            )

        jobs = self._build_jobs(request)
        if not jobs:
            raise PlanValidationError(
                ErrorCode.VALIDATION_FAILED,
                "当前意图无法编译出任何 Job",
                details={"task_kinds": [kind.value for kind in intent.task_kinds]},
            )
        return validate_plan(
            JobDag(jobs=jobs),
            limits=self._limits,
            capabilities=self._capabilities,
        )

    def _build_jobs(self, request: CompileInput) -> list[PlanJob]:
        kinds = set(request.intent.task_kinds)
        jobs: list[PlanJob] = []

        read_job = self._read_job(request, kinds)
        if read_job is not None:
            jobs.append(read_job)

        if self._conversion_precedes_edit(request.intent.steps):
            jobs.extend(self._conversion_jobs(request, jobs))
            jobs.extend(self._edit_jobs_after_conversion(request, jobs))
            self._ensure_type_coverage(jobs, request.intent)
            return jobs

        jobs.extend(self._edit_jobs(request, kinds))

        # Independent delivery intents start from their own inputs. Conversion
        # jobs are attached later to an explicit producer or upload.
        template_job = self._template_job(request, kinds, None)
        if template_job is not None:
            jobs.append(template_job)

        generate_jobs, _ = self._generate_jobs(
            request,
            kinds,
            None,
        )
        jobs.extend(generate_jobs)

        compose_job = self._compose_job(request, kinds, None)
        if compose_job is not None:
            jobs.append(compose_job)

        jobs.extend(self._conversion_jobs(request, jobs))
        self._ensure_type_coverage(jobs, request.intent)
        return jobs

    # ------------------------------------------------------------------ jobs

    def _read_job(self, request: CompileInput, kinds: set[TaskKind]) -> PlanJob | None:
        if TaskKind.READ not in kinds:
            return None
        selected = request.base_files or request.files
        if not selected:
            raise PlanValidationError(
                ErrorCode.JOB_INPUT_UNAVAILABLE,
                "读取任务需要至少一个输入文件",
                details={"file_count": 0},
            )
        return PlanJob(
            job_id="read-1",
            job_type=JobType.READ,
            goal=self._goal_for_kind(request.intent, TaskKind.READ),
            input_refs=self._file_refs(request, selected),
            depends_on=[],
            output=None,
            operation=PlanOperation(
                tool=READ_TOOL,
                arguments={"deliverable": False},
                expected_effect="产出带来源定位的回答或提取结论",
            ),
            verification_checks=list(_DEFAULT_VERIFICATION[JobType.READ]),
        )

    def _edit_jobs(
        self,
        request: CompileInput,
        kinds: set[TaskKind],
    ) -> list[PlanJob]:
        if TaskKind.EDIT not in kinds:
            return []
        candidates = request.base_files or tuple(
            profile
            for profile in request.files
            if request.roles[profile.file_id]
            in {FileRole.SOURCE_FILE, FileRole.DATA_SOURCE}
        )
        if not candidates:
            raise PlanValidationError(
                ErrorCode.JOB_INPUT_UNAVAILABLE,
                "编辑任务需要至少一个可用基准文件",
                details={"file_count": len(request.files)},
            )
        jobs: list[PlanJob] = []
        for index, candidate in enumerate(candidates, start=1):
            output = self._producer_output_for_index(
                request.intent,
                index - 1,
                (candidate,),
                frozenset({candidate.format}),
            )
            job_id = f"edit-{index}"
            arguments: dict[str, JsonValue] = {
                "output_label": output.label,
                "hard_constraints": list(request.intent.hard_constraints),
            }
            if (
                candidate.format is SupportedFormat.XLSX
                and _requires_excel_recalculation(request.intent)
            ):
                arguments["recalculate"] = True
            jobs.append(
                PlanJob(
                    job_id=job_id,
                    job_type=JobType.EDIT,
                    goal=self._goal_for_kind(request.intent, TaskKind.EDIT),
                    input_refs=self._file_refs(
                        request,
                        (candidate,),
                        default_role=FileRole.SOURCE_FILE,
                    ),
                    output=PlanOutput(
                        format=output.format,
                        artifact_slot=f"{job_id}-output",
                    ),
                    operation=PlanOperation(
                        tool=EDIT_TOOL,
                        arguments=arguments,
                        expected_effect="按用户要求修改指定区域并输出新文件",
                    ),
                    verification_checks=list(
                        _DEFAULT_VERIFICATION[JobType.EDIT]
                    ),
                ),
            )
        return jobs

    def _edit_jobs_after_conversion(
        self,
        request: CompileInput,
        predecessors: list[PlanJob],
    ) -> list[PlanJob]:
        output = self._output_for(request.intent, request.files)
        if output.format not in DIRECT_GENERATION_FORMATS:
            raise PlanValidationError(
                ErrorCode.VALIDATION_FAILED,
                f"编辑步骤不能输出 {output.format.value}",
                details={"output_format": output.format.value},
            )

        jobs: list[PlanJob] = []
        editable_predecessors = [
            job
            for job in predecessors
            if job.job_type is JobType.CONVERT
            and job.output is not None
            and job.output.format in DIRECT_GENERATION_FORMATS
        ]
        if not editable_predecessors:
            raise PlanValidationError(
                ErrorCode.JOB_INPUT_UNAVAILABLE,
                "编辑步骤之前没有可编辑的转换产物",
                details={"reason": "editable_conversion_output_missing"},
            )

        for index, predecessor in enumerate(editable_predecessors, start=1):
            job_id = f"edit-{index}"
            arguments: dict[str, JsonValue] = {
                "output_label": output.label,
                "hard_constraints": list(request.intent.hard_constraints),
            }
            if (
                output.format is SupportedFormat.XLSX
                and _requires_excel_recalculation(request.intent)
            ):
                arguments["recalculate"] = True
            jobs.append(
                PlanJob(
                    job_id=job_id,
                    job_type=JobType.EDIT,
                    goal=self._goal_for_kind(request.intent, TaskKind.EDIT),
                    input_refs=[
                        PlanInputRef(
                            kind="job_artifact",
                            id=predecessor.job_id,
                            role=FileRole.SOURCE_FILE,
                            ordinal=0,
                        ),
                    ],
                    depends_on=[predecessor.job_id],
                    output=PlanOutput(
                        format=output.format,
                        artifact_slot=f"{job_id}-output",
                    ),
                    operation=PlanOperation(
                        tool=EDIT_TOOL,
                        arguments=arguments,
                        expected_effect="按用户要求修改指定区域并输出新文件",
                    ),
                    verification_checks=list(_DEFAULT_VERIFICATION[JobType.EDIT]),
                ),
            )
        return jobs

    def _template_job(
        self,
        request: CompileInput,
        kinds: set[TaskKind],
        previous: str | None,
    ) -> PlanJob | None:
        if TaskKind.TEMPLATE_GENERATE not in kinds:
            return None
        templates = tuple(
            profile
            for profile in request.files
            if request.roles[profile.file_id] is FileRole.TEMPLATE
        )
        if len(templates) != 1:
            raise PlanValidationError(
                ErrorCode.TEMPLATE_MAPPING_REQUIRED,
                "模板生成任务必须恰好声明一个模板文件",
                details={"template_count": len(templates)},
            )
        data_sources = tuple(
            profile
            for profile in request.files
            if request.roles[profile.file_id] is FileRole.DATA_SOURCE
        )
        output = self._producer_output(
            request.intent,
            templates,
            frozenset({templates[0].format}),
        )
        ordered = (*templates, *data_sources)
        return PlanJob(
            job_id="template-1",
            job_type=JobType.TEMPLATE_GENERATE,
            goal=request.intent.goal,
            input_refs=self._uploaded_refs(request, ordered),
            depends_on=[previous] if previous is not None else [],
            output=PlanOutput(
                format=output.format,
                artifact_slot="template-1-output",
            ),
            operation=PlanOperation(
                tool=TEMPLATE_TOOL,
                arguments={
                    "template_file_id": str(templates[0].file_id),
                    "data_source_count": len(data_sources),
                    "output_label": output.label,
                },
                expected_effect="按模板标记填入数据源并输出单一新文件",
            ),
            verification_checks=list(
                _DEFAULT_VERIFICATION[JobType.TEMPLATE_GENERATE],
            ),
        )

    def _generate_jobs(
        self,
        request: CompileInput,
        kinds: set[TaskKind],
        previous: str | None,
    ) -> tuple[list[PlanJob], str | None]:
        if TaskKind.GENERATE_FROM_SCRATCH not in kinds:
            return [], previous
        intent = request.intent
        spec = parse_generation_spec(intent.generation.structure)
        outputs = list(intent.outputs)
        if not outputs:
            outputs = [IntentOutput(label=spec.title, format=spec.target_format)]
        requested_formats = {output.format for output in outputs}
        if spec.target_format not in requested_formats:
            raise PlanValidationError(
                ErrorCode.GENERATION_SPEC_INVALID,
                "generation spec target must be one of the requested outputs",
                details={
                    "spec_target_format": spec.target_format.value,
                    "output_format": outputs[0].format.value,
                    "output_formats": sorted(
                        item.value for item in requested_formats
                    ),
                },
            )

        jobs: list[PlanJob] = []
        latest = previous
        for index, output in enumerate(outputs, start=1):
            generated_jobs, _ = self._generate_jobs_single(
                request,
                kinds,
                previous,
                output_override=output,
                allow_format_override=True,
            )
            generate_id = f"generate-{index}"
            convert_id = f"convert-{index}"
            id_map = {
                job.job_id: generate_id
                if job.job_type is JobType.GENERATE_FROM_SCRATCH
                else convert_id
                for job in generated_jobs
            }
            for job in generated_jobs:
                remapped = job.model_copy(
                    update={
                        "job_id": id_map[job.job_id],
                        "depends_on": [id_map.get(item, item) for item in job.depends_on],
                        "input_refs": [
                            ref.model_copy(
                                update={"id": id_map.get(ref.id, ref.id)},
                            )
                            if ref.kind == "job_artifact"
                            else ref
                            for ref in job.input_refs
                        ],
                        "output": (
                            job.output.model_copy(
                                update={
                                    "artifact_slot": (
                                        f"{id_map[job.job_id]}-output"
                                    ),
                                },
                            )
                            if job.output is not None
                            else None
                        ),
                    },
                )
                jobs.append(remapped)
                latest = remapped.job_id
        return jobs, latest

    def _generate_jobs_single(
        self,
        request: CompileInput,
        kinds: set[TaskKind],
        previous: str | None,
        *,
        output_override: IntentOutput | None = None,
        allow_format_override: bool = False,
    ) -> tuple[list[PlanJob], str | None]:
        if TaskKind.GENERATE_FROM_SCRATCH not in kinds:
            return [], previous
        intent = request.intent
        spec = parse_generation_spec(intent.generation.structure)
        output = output_override or self._output_for(intent, request.files)
        if not allow_format_override and output.format is not spec.target_format:
            raise PlanValidationError(
                ErrorCode.GENERATION_SPEC_INVALID,
                "生成规格的目标格式与意图声明的输出格式不一致",
                details={
                    "spec_target_format": spec.target_format.value,
                    "output_format": output.format.value,
                },
            )
        generation_format = (
            PDF_SPLIT_SOURCE
            if output.format is SupportedFormat.PDF
            else output.format
        )
        if generation_format not in DIRECT_GENERATION_FORMATS:
            raise PlanValidationError(
                ErrorCode.GENERATION_SPEC_INVALID,
                f"不能直接生成 {generation_format.value}，必须拆为生成加转换",
                details={"target_format": spec.target_format.value},
            )
        sources = self._generation_sources(request, spec, intent.generation.source_file_ids)
        jobs = [
            PlanJob(
                job_id="generate-1",
                job_type=JobType.GENERATE_FROM_SCRATCH,
                goal=intent.goal,
                input_refs=self._uploaded_refs(request, sources),
                depends_on=[previous] if previous is not None else [],
                output=PlanOutput(
                    format=generation_format,
                    artifact_slot="generate-1-output",
                ),
                operation=PlanOperation(
                    tool=GENERATE_TOOL,
                    arguments={
                        "generation_spec": spec_payload(
                            spec,
                            target_format=generation_format,
                        ),
                        "output_label": output.label,
                        "requested_target_format": output.format.value,
                    },
                    expected_effect="按生成规格构建单一新文件",
                ),
                verification_checks=list(
                    _DEFAULT_VERIFICATION[JobType.GENERATE_FROM_SCRATCH],
                ),
            ),
        ]
        latest = "generate-1"
        if output.format is SupportedFormat.PDF:
            jobs.append(
                self._convert_job(
                    job_id="convert-1",
                    source_format=generation_format,
                    target_format=SupportedFormat.PDF,
                    predecessor="generate-1",
                    label=output.label,
                ),
            )
            latest = "convert-1"
        return jobs, latest

    @staticmethod
    def _generation_sources(
        request: CompileInput,
        spec: GenerationSpec,
        intent_source_ids: list[UUID],
    ) -> tuple[FileProfile, ...]:
        """Sources for a generation job: declared files only, and they must exist."""

        declared = {profile.file_id for profile in request.files}
        requested = {*intent_source_ids, *spec.source_file_ids}
        unknown = sorted(str(item) for item in requested - declared)
        if unknown:
            raise PlanValidationError(
                ErrorCode.JOB_INPUT_UNAVAILABLE,
                "从零生成引用了任务中不存在的来源文件",
                details={"unknown_file_ids": unknown},
            )
        return tuple(
            profile for profile in request.files if profile.file_id in requested
        )

    def _compose_job(
        self,
        request: CompileInput,
        kinds: set[TaskKind],
        previous: str | None,
    ) -> PlanJob | None:
        if TaskKind.IMAGE_COMPOSE not in kinds:
            return None
        images = tuple(
            profile
            for profile in request.files
            if request.roles[profile.file_id] is FileRole.REFERENCE_IMAGE
        )
        if not images:
            raise PlanValidationError(
                ErrorCode.JOB_INPUT_UNAVAILABLE,
                "图片合成任务需要至少一张图片",
                details={"image_count": 0},
            )
        output = self._output_for(request.intent, images)
        return PlanJob(
            job_id="compose-1",
            job_type=JobType.IMAGE_COMPOSE,
            goal=request.intent.goal,
            input_refs=self._uploaded_refs(request, images),
            depends_on=[previous] if previous is not None else [],
            output=PlanOutput(format=output.format, artifact_slot="compose-1-output"),
            operation=PlanOperation(
                tool=COMPOSE_TOOL,
                arguments={"image_count": len(images), "output_label": output.label},
                expected_effect="按输入顺序合成单一结果或有序结果集",
            ),
            verification_checks=list(_DEFAULT_VERIFICATION[JobType.IMAGE_COMPOSE]),
        )

    def _conversion_jobs(
        self,
        request: CompileInput,
        existing_jobs: list[PlanJob],
    ) -> list[PlanJob]:
        jobs = list(existing_jobs)
        added: list[PlanJob] = []
        next_index = self._next_convert_index(jobs)
        convert_goal = self._goal_for_kind(request.intent, TaskKind.CONVERT)
        for target in request.intent.conversion_targets:
            label = target.label or (
                f"{target.source_format.value} 转 {target.target_format.value}"
            )
            producers = tuple(
                job
                for job in jobs
                if job.output is not None
                and job.output.format is target.source_format
            )
            if producers:
                for producer in producers:
                    assert producer.output is not None
                    job = self._convert_job(
                        job_id=f"convert-{next_index}",
                        source_format=producer.output.format,
                        target_format=target.target_format,
                        predecessor=producer.job_id,
                        label=label,
                        goal=convert_goal,
                    )
                    next_index += 1
                    jobs.append(job)
                    added.append(job)
                continue

            matching = tuple(
                profile
                for profile in (request.base_files or request.files)
                if profile.format is target.source_format
            )
            if not matching:
                raise PlanValidationError(
                    ErrorCode.JOB_INPUT_UNAVAILABLE,
                    f"没有可转换的 {target.source_format.value} 文件",
                    details={
                        "source_format": target.source_format.value,
                        "target_format": target.target_format.value,
                    },
                )
            for profile in matching:
                job = self._convert_from_file(
                    job_id=f"convert-{next_index}",
                    target=target,
                    request=request,
                    profile=profile,
                    label=label,
                    goal=convert_goal,
                )
                next_index += 1
                jobs.append(job)
                added.append(job)
        return added

    def _convert_from_file(
        self,
        job_id: str,
        target: ConversionTarget,
        request: CompileInput,
        profile: FileProfile,
        label: str,
        goal: str,
    ) -> PlanJob:
        return PlanJob(
            job_id=job_id,
            job_type=JobType.CONVERT,
            goal=goal,
            input_refs=self._file_refs(request, (profile,)),
            depends_on=[],
            output=PlanOutput(
                format=target.target_format,
                artifact_slot=f"{job_id}-output",
            ),
            operation=PlanOperation(
                tool=CONVERT_TOOL,
                arguments={
                    "source_format": target.source_format.value,
                    "target_format": target.target_format.value,
                    "output_label": label,
                },
                expected_effect="输出目标格式的新文件并记录保真与损失项",
            ),
            verification_checks=list(_DEFAULT_VERIFICATION[JobType.CONVERT]),
        )

    @staticmethod
    def _next_convert_index(jobs: list[PlanJob]) -> int:
        indices: list[int] = []
        for job in jobs:
            prefix, separator, suffix = job.job_id.partition("-")
            if prefix == "convert" and separator and suffix.isdigit():
                indices.append(int(suffix))
        return max(indices, default=0) + 1

    def _convert_job(
        self,
        *,
        job_id: str,
        source_format: SupportedFormat,
        target_format: SupportedFormat,
        predecessor: str,
        label: str,
        goal: str | None = None,
    ) -> PlanJob:
        return PlanJob(
            job_id=job_id,
            job_type=JobType.CONVERT,
            goal=goal
            or f"将 {source_format.value} 转换为 {target_format.value}",
            input_refs=[
                PlanInputRef(
                    kind="job_artifact",
                    id=predecessor,
                    role=FileRole.CONVERSION_INPUT,
                    ordinal=0,
                ),
            ],
            depends_on=[predecessor],
            output=PlanOutput(
                format=target_format,
                artifact_slot=f"{job_id}-output",
            ),
            operation=PlanOperation(
                tool=CONVERT_TOOL,
                arguments={
                    "source_format": source_format.value,
                    "target_format": target_format.value,
                    "output_label": label,
                },
                expected_effect="输出目标格式的新文件并记录保真与损失项",
            ),
            verification_checks=list(_DEFAULT_VERIFICATION[JobType.CONVERT]),
        )

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _conversion_precedes_edit(steps: Sequence[IntentStep]) -> bool:
        convert_index: int | None = None
        edit_index: int | None = None
        for index, step in enumerate(steps):
            if step.task_kind is TaskKind.CONVERT and convert_index is None:
                convert_index = index
            elif step.task_kind is TaskKind.EDIT and edit_index is None:
                edit_index = index
        return (
            convert_index is not None
            and edit_index is not None
            and convert_index < edit_index
        )

    @staticmethod
    def _goal_for_kind(intent: Intent, task_kind: TaskKind) -> str:
        goals = list(
            dict.fromkeys(
                step.goal
                for step in intent.steps
                if step.task_kind is task_kind
            ),
        )
        return "；".join(goals)[:1000] if goals else intent.goal

    @staticmethod
    def _ensure_type_coverage(
        jobs: list[PlanJob],
        intent: Intent,
    ) -> None:
        actual = {job.job_type.value for job in jobs}
        missing = [kind.value for kind in intent.task_kinds if kind.value not in actual]
        if missing:
            raise PlanValidationError(
                ErrorCode.VALIDATION_FAILED,
                "不同任务类型必须拆分为独立 Job",
                details={"missing_job_types": missing},
            )

    @staticmethod
    def _uploaded_refs(
        request: CompileInput,
        profiles: tuple[FileProfile, ...],
    ) -> list[PlanInputRef]:
        return [
            PlanInputRef(
                kind="uploaded_file",
                id=str(profile.file_id),
                role=request.roles[profile.file_id],
                ordinal=ordinal,
            )
            for ordinal, profile in enumerate(profiles)
        ]

    @staticmethod
    def _file_refs(
        request: CompileInput,
        profiles: tuple[FileProfile, ...],
        *,
        default_role: FileRole | None = None,
    ) -> list[PlanInputRef]:
        return [
            PlanInputRef(
                kind=(
                    "artifact"
                    if profile.source_kind == "artifact"
                    else "uploaded_file"
                ),
                id=str(profile.file_id),
                role=default_role or request.roles[profile.file_id],
                ordinal=ordinal,
            )
            for ordinal, profile in enumerate(profiles)
        ]

    @staticmethod
    def _producer_output_for_index(
        intent: Intent,
        index: int,
        profiles: tuple[FileProfile, ...],
        source_formats: frozenset[SupportedFormat],
    ) -> IntentOutput:
        output = PlanCompiler._output_for_index(intent, index, profiles)
        for target in intent.conversion_targets:
            if (
                target.target_format is output.format
                and target.source_format in source_formats
            ):
                return IntentOutput(
                    label=output.label,
                    format=target.source_format,
                    source_job_hint=output.source_job_hint,
                )
        return output

    @staticmethod
    def _producer_output(
        intent: Intent,
        profiles: tuple[FileProfile, ...],
        source_formats: frozenset[SupportedFormat],
    ) -> IntentOutput:
        return PlanCompiler._producer_output_for_index(
            intent,
            0,
            profiles,
            source_formats,
        )

    @staticmethod
    def _output_for_index(
        intent: Intent,
        index: int,
        profiles: tuple[FileProfile, ...],
    ) -> IntentOutput:
        if index < len(intent.outputs):
            return intent.outputs[index]
        return PlanCompiler._output_for(intent, profiles)

    @staticmethod
    def _output_for(
        intent: Intent,
        profiles: tuple[FileProfile, ...],
    ) -> IntentOutput:
        if intent.outputs:
            return intent.outputs[0]
        if intent.conversion_targets:
            last = intent.conversion_targets[-1]
            return IntentOutput(
                label=f"{last.source_format.value} 转 {last.target_format.value}",
                format=last.target_format,
            )
        if profiles:
            return IntentOutput(
                label=profiles[0].original_name,
                format=profiles[0].format,
            )
        if intent.generation.requested:
            return IntentOutput(label="生成结果", format=SupportedFormat.DOCX)
        raise PlanValidationError(
            ErrorCode.VALIDATION_FAILED,
            "交付型任务必须声明输出格式",
            details={"task_kinds": [kind.value for kind in intent.task_kinds]},
        )


def _requires_excel_recalculation(intent: Intent) -> bool:
    requested = {
        operation.strip().casefold()
        for operation in intent.required_operations
    }
    return bool(requested & _EXCEL_RECALCULATION_OPERATIONS)
