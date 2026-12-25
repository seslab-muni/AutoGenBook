-- Word export (issue #364): only the document's own figures go into the .docx.
-- pandoc's docx writer embeds whatever an image points at - a local file anywhere,
-- or a URL it fetches - and section text is written by a model and by editors.
-- Run with --sandbox (pandoc then reads no file and fetches nothing itself); this
-- filter loads the figures the assembly copied to `figures/` (relative to the
-- working directory, the run's out/) into the media bag, and turns any other
-- image into its alternative text.
local SAFE = "^figures/[%w_.%-]+$"

local MIME = { png = "image/png", jpg = "image/jpeg", jpeg = "image/jpeg", gif = "image/gif", svg = "image/svg+xml" }

function Image(img)
  local src = img.src
  if src:match(SAFE) and not src:find("%.%.") then
    local ext = (src:match("%.(%w+)$") or ""):lower()
    local file = io.open(src, "rb")
    if file and MIME[ext] then
      local data = file:read("a")
      file:close()
      pandoc.mediabag.insert(src, MIME[ext], data)
      return img
    end
    if file then file:close() end
  end
  return img.caption
end
