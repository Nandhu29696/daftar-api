-- D-054: Ask Daftar runs are logged in agent_runs like the other agents (metrics only).
alter type public.agent_name add value if not exists 'assistant';
