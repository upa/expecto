# Conversations with the LLMs

expecto keeps two conversations, one with the agent and one with the judge. The API is stateless: every request contains the entire conversation so far. This document describes what the two conversations contain, and how expecto keeps them fast, affordable, and short enough. [Design.md](Design.md) introduces the terms.

## Two conversations

```
 agent                                        judge
 system     instructions, skills, AGENTS.md   system   instructions
 user       query 1 with the screen           user     command 1
 assistant  tool call                         user     command 2
 tool       result                            user     command 3
 ...                                          ...
 assistant  final answer
 user       query 2 with the new output
 ...
```

The two conversations are separate so that neither influences the other. The agent never learns how the judge rated a command. If it did, it could rephrase a command until the rating is low. [Safeguard.md](Safeguard.md#judge) explains what the judge learns about the work of the agent.

The conversation with the agent lasts for the whole session. The agent therefore remembers earlier queries, including those that ended with an error or Ctrl-C.

## Instructions to the agent

The system message consists of expecto's own instructions, the list of available skills, a note on MCP tools if there are any, and the content of the user's `AGENTS.md`. The user's file adds knowledge about their environment, such as host names and preferred commands. It does not replace the rules for using the tools. The system message is built when the session starts and does not change after that.

## What a query carries

The first query of a conversation carries the captured screen with the lines that have scrolled off. Each later query carries only the output that has appeared since the previous execution, because the earlier output is already in the conversation. In this way, the agent also learns what the user has done by hand between two queries.

If the text is too long, expecto keeps the end, because the latest output matters most. The user's request comes last in the message.

Every tool call in the conversation needs a result, or the API rejects the next request. expecto therefore records a result for every call, including calls that were declined, interrupted, or never carried out.

## Prompt cache

LLM backends keep the processed form of recent requests. If a new request begins with exactly the same text as an earlier one, that part is cheaper and faster. Because each request repeats the whole conversation, almost all of the request can come from this cache, but only if nothing at the beginning changes.

This is why expecto only appends to a conversation. The instructions, the tool definitions, and the list of skills stay fixed for the session. Each request for a rating adds exactly one message. The cache starts anew after a compaction, after `/clear`, and after a change of the model.

## Compaction

A conversation cannot grow without limit. The context window of the model is finite, and every request pays for the whole conversation. When the conversation reaches a set percentage of the context window (`compact_thresh_percent`), expecto has the LLM summarize the session: the environment, what has been done, and what is worth remembering. A new conversation then begins with the same instructions. Its first message carries the summary, the captured screen, and the next query.

The threshold leaves room for the work of one more query and for the request that asks for the summary.

Compaction starts after an execution and runs in the background, so the user can go on working. If the user submits a query while the compaction is running, expecto first waits for the summary. If compaction fails, the conversation stays as it is, and expecto tries again after the next execution. `/compact` compacts at once. The user waits for it and can stop it with Ctrl-C, which leaves the conversation as it is.

The judge's conversation restarts at the same time, but without a summary. It keeps only the user's past queries, because one of them may contain a restriction, such as "do not commit", that still holds.

`/clear` starts both conversations over without a summary, and the judge forgets the past queries too. The next query carries the captured screen again.

**Limitation:** compaction does not run during an execution. A single long execution can therefore outgrow the context window. The next request then fails, and so may the compaction, whose request is longer still. The user can then start over with `/clear`.

## Records of the conversations

- **The request log** (`log_file`) records the queries, the requests and responses of the agent, and the requests to the judge with its ratings, one JSON object per line. Each request is logged with only the messages that are new, so the log does not repeat the conversation.
- **`/dump`** saves the conversation with the agent or the judge as it stands, in the form of a request to the LLM. The ratings are missing, because they are not part of the conversation. What expecto adds only with the next message is missing too: the summary after a compaction, and the events since the last rating.
