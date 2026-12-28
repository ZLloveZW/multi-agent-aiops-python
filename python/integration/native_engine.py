"""Run the vendored HolmesGPT Python library without importing its HTTP application."""

import os
from pathlib import Path

from holmes.config import DEFAULT_CONFIG_LOCATION, Config
from holmes.core.conversations import build_chat_messages
from holmes.core.models import ChatRequest, ChatResponse
from holmes.core.tools import SERVER_TOOLSET_TAGS, PrerequisiteCacheMode
from holmes.core.tools_utils.filesystem_result_storage import tool_result_storage
from holmes.core.tools_utils.frontend_tools import inject_frontend_tools
from holmes.core.tracing import TracingFactory
from integration.skill_tools import bind_session, include_index, make_store


class NativeEngine:
    def __init__(self, configure):
        self.config = Config.load_from_file(Path(DEFAULT_CONFIG_LOCATION))
        overlay = os.getenv("OPS_LEARNED_SKILLS")
        configure(self.config, managed=bool(overlay))
        self.tracer = TracingFactory.create_tracer(trace_type=os.getenv("HOLMES_TRACE_BACKEND"))
        self.store = None
        if overlay:
            seeds = Path(os.getenv("OPS_SKILLS_DIR", Path(__file__).resolve().parents[1] / "skills"))
            self.store = make_store(
                seeds, Path(overlay), fixture=os.getenv("OPS_SKILL_TEMPORARY_DEMO") == "1"
            )

    def investigate(self, payload):
        chat = ChatRequest.model_validate(payload)
        if not chat.ask or chat.stream or chat.conversation_history or chat.enable_tool_approval:
            raise ValueError("An investigation must be a single independent request")
        config = self.config
        skills = config.get_skill_catalog()
        dal = config.dal
        with tool_result_storage() as work:
            ai = config.create_toolcalling_llm(
                dal=dal,
                toolset_tag_filter=SERVER_TOOLSET_TAGS,
                enable_all_toolsets_possible=False,
                prerequisite_cache=PrerequisiteCacheMode.DISABLED,
                reuse_executor=True,
                model=chat.model,
                tracer=self.tracer,
                tool_results_dir=work,
            )
            session = None
            if self.store is not None:
                if chat.frontend_tools:
                    raise ValueError("Managed investigations cannot add tools")
                session = self.store.session(skills.list_available_skills() if skills else ())
                ai = bind_session(ai, session)
            messages = build_chat_messages(
                chat.ask,
                None,
                ai=ai,
                config=config,
                global_instructions=dal.get_global_instructions_for_account(),
                additional_system_prompt=chat.additional_system_prompt,
                skills=skills,
            )
            if session:
                include_index(messages, session)
            elif chat.frontend_tools:
                ai, pause = inject_frontend_tools(ai, chat.frontend_tools)
                if pause:
                    raise ValueError("Only non-interactive tools are supported")
            context = {"cluster_name": config.cluster_name} if config.cluster_name else {}
            result = ai.call(messages=messages, response_format=chat.response_format, request_context=context)
            return ChatResponse(
                analysis=result.result,
                tool_calls=result.tool_calls,
                conversation_history=[],
                metadata=result.metadata,
                pending_approvals=getattr(result, "pending_approvals", None),
            ).model_dump(mode="json", exclude={"conversation_history"})
