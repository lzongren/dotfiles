-- Args: init.lua path, file with `devbox status --raw` stdout, or FAIL
local initPath, fixture = arg[1], arg[2]

local function noop() end
local canvasObj = setmetatable({}, {__index = function() return noop end})

hs = {
  execute = function(cmd)
    print("CMD " .. cmd)
    if fixture == "FAIL" then return "", false end
    local f = assert(io.open(fixture))
    local out = f:read("*a")
    f:close()
    return out, true
  end,
  canvas = {
    new = function() return canvasObj end,
    windowLevels = {floating = 0},
    windowBehaviors = {canJoinAllSpaces = 0},
  },
  styledtext = {new = function(text)
    print("TEXT " .. text)
    return text
  end},
  hotkey = {bind = noop},
  timer = {doEvery = noop},
  fs = {
    pathToAbsolute = function(path)
      local p = io.popen("realpath '" .. path .. "' 2>/dev/null")
      local real = p:read("*l")
      p:close()
      return real
    end,
    attributes = function(path)
      local f = io.open(path)
      if f then f:close() return {} end
    end,
  },
}
package.preload["hs.ipc"] = function() return {} end

dofile(initPath)
