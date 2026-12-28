import logging

from jinja2 import TemplateError
from jinja2.sandbox import SandboxedEnvironment

from chatbot.models import LLMProvider

logger = logging.getLogger('django')

# Sandboxed: prompts are stored/editable data, so templates must not reach Python internals.
_jinja_env = SandboxedEnvironment()


class PromptBuilder:
    """Centralized prompt building logic"""

    @staticmethod
    def get_prompt_context(chat_session):
        """Return the session's injected context dict (`session_context['context']`), or None when absent.

        Only external-app sessions carry a context; native sessions return None.
        Non-dict or empty context is treated as absent.
        """
        session_context = getattr(chat_session, 'session_context', None)
        if not isinstance(session_context, dict):
            return None
        context = session_context.get('context')
        if not isinstance(context, dict) or not context:
            return None
        return context

    @staticmethod
    def render_variables_in_prompt(prompt, context):
        """Render session context variables (e.g. `{{ school_name }}`) into a prompt with Jinja.

        No context: prompt returned untouched, so prompts of sessions without context are never
        parsed as templates. Missing keys render as "" (Jinja default). Invalid template: logged and raised.
        """
        if not prompt or not context:
            return prompt
        try:
            return _jinja_env.from_string(prompt).render(context)
        except TemplateError as e:
            logger.error(f"Failed to render prompt variables (keys: {list(context.keys())}): {e}")
            raise

    @staticmethod
    def build_system_prompt(company_bot, state_machine=None, context=None):
        """Build system prompt based on provider type"""

        system_parts = [PromptBuilder.render_variables_in_prompt(company_bot.context.strip(), context)]

        if state_machine and state_machine.context:
            system_parts.append(
                PromptBuilder.render_variables_in_prompt(state_machine.context.strip(), context)
            )

        if state_machine and state_machine.completion_criteria:
            completion_criteria = PromptBuilder.render_variables_in_prompt(
                state_machine.completion_criteria.strip(), context
            )
            system_parts.append(f"Completion Criteria:\n{completion_criteria}")

        tool_context = ""
        if (state_machine and
                hasattr(state_machine, 'tool_context') and
                state_machine.tool_context and
                state_machine.tool_context.strip()):
            tool_context = None
        elif company_bot.tool_context and company_bot.tool_context.strip():
            tool_context = company_bot.tool_context.strip()

        if company_bot.provider == LLMProvider.BEDROCK_CONVERSE:
            result = [{'text': system_parts[0]}]
            if len(system_parts) > 1:
                result.append({'text': "\n\n".join(system_parts[1:])})
            if tool_context:
                result.append({'text': tool_context})
            return result

        elif company_bot.provider == LLMProvider.OPENAI:
            return [{
                'role': 'system',
                'content': "\n\n".join(system_parts)
            }]

        return []
