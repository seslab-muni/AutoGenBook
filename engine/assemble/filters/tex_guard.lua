-- Pandoc passes math to LaTeX verbatim. Formulas come from the model, from source documents and
-- bibliographic records it read, and from users, so one could otherwise read files (\input) or
-- run Lua (\directlua, which sees the build's environment) while the PDF is compiled. A formula
-- that names a control sequence able to do that is set as literal code instead. (Raw LaTeX -
-- `{=latex}` spans and blocks - is kept out by the reader's `-raw_attribute`.)

-- Control sequences matched whole (lower-cased).
local DENY = {}
for name in ([[
  def edef gdef xdef let futurelet global long outer protected read readline write message
  special shipout immediate endinput scantokens scantextokens primitive jobname
  uppercase lowercase escapechar endlinechar newlinechar afterassignment aftergroup
  closein closeout openin openout begincsname ifcsname lastnamedcs csstring
]]):gmatch("%S+") do
  DENY[name] = true
end

-- Substrings of a (lower-cased) control-sequence name that make it unsafe.
local DENY_PARTS = {
  "lua", "pdf", "input", "include", "file", "csname", "catcode", "lccode", "uccode", "sfcode",
  "mathcode", "delcode", "expl", "makeat", "every", "package", "documentclass", "command",
  "expandafter", "expandargs", "usename", "verbatim", "listing", "minted",
}

-- `\begin{...}`/`\end{...}` environments whose name contains one of these.
local DENY_ENVIRONMENTS = { "lua", "file", "verbatim", "listing", "minted", "comment" }

local function contains_any(text, parts)
  for _, part in ipairs(parts) do
    if text:find(part, 1, true) then
      return true
    end
  end
  return false
end

local function unsafe(tex)
  -- ^^5c is a backslash to TeX; @ only names internals after \makeatletter.
  if tex:find("^^", 1, true) or tex:find("\\[%a]*@") then
    return true
  end
  for name in tex:gmatch("\\(%a+)") do
    local lower = name:lower()
    if DENY[lower] or contains_any(lower, DENY_PARTS) then
      return true
    end
  end
  for environment in tex:gmatch("\\begin%s*{%s*([^}]*)}") do
    if contains_any(environment:lower(), DENY_ENVIRONMENTS) then
      return true
    end
  end
  return false
end

function Math(el)
  if unsafe(el.text) then
    local delimiter = el.mathtype == "DisplayMath" and "$$" or "$"
    return pandoc.Code(delimiter .. el.text .. delimiter)
  end
end

-- `::: tex-toc` (engine.assemble.latex.TOC_CLASS): the table of contents, the one LaTeX command
-- the engine itself places in a document.
function Div(el)
  if el.classes:includes("tex-toc") then
    return pandoc.RawBlock("latex", "\\tableofcontents")
  end
end
