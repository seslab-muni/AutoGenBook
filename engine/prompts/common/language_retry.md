---
id: common/language_retry
description: Follow-up after a reply in the wrong language (engine/agents/base.py language guard).
placeholders: [language_name, detected_name]
---
Your previous reply was written in {detected_name}, but this document is in {language_name}. Answer the same task again with every piece of document text in {language_name}: translate nothing into {detected_name}, keep cite keys, code, formulas, proper names and quoted titles as they are, and do not mention this correction.
