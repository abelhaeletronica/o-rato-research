# Limitations and experimental status

This is an experimental release. CLI names and generation prompts retain
Portuguese terms. The operational environment used for development is macOS with
Python 3.12+. Native Windows lacks required POSIX features. A complete end-to-end
installation on other systems is not claimed.

Models, inference services, GitHub CLI and credentials are external dependencies.
No model weights, user API keys, corpus, databases, embeddings or conversations
are bundled. The tokenizer resource is separate from model weights and is fixed
by hash. Its upstream notices are included with the resource.

Source verification establishes correspondence to a file version. It does not
establish bibliographic accuracy, transcription quality or the truth of a passage.
Lexical excerpts can select headings or tables of contents. Semantic rankings can
surface indirect relationships. These are known limits, not relevance guarantees.

Flexible vector segments do not overlap, while the independent generative reading
parts retain their own chunking policy. Structural recognition is heuristic and
must not be treated as a universal chapter or authorship parser.

The GitHub dialogue uses polling, requires a running Mac session for its packaged
LaunchAgent, and requires explicit private-repository configuration. Its text
provider can transmit selected research content outside the local machine.

Historical tests that require private research data are kept outside the public
export. Generic tests and the synthetic examples do not require that material.
The public package is extracted from an explicit file list and contains no private
Git history. The previously public repository and published scholarly metadata
retain their own history.

Multivector comparison requires the separately configured inference environment
and model files described in configuration. Core dependency installation alone
does not enable it. Full model quality and cross-platform performance have not
been established by the synthetic examples.
