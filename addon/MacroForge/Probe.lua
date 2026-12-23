-- MacroForge probe: read-only capability tests. Runs by itself when the game was updated (see the end
-- of this file) or with /mf probe. Nothing here casts,
-- targets or automates anything; it only asks the client what it supports, using
-- public functions, and saves the answers to SavedVariables (MacroForgeProbe).
--   * slash commands: every SLASH_* global the client defines
--   * conditionals:   run through SecureCmdOptionParse, the parser macros use
--   * API presence:   does this global function / namespace exist on this build
-- macroforge.py then turns the result into reference/compat-<toc>.md.

local FORMAT = 2  -- raise this when the probe records something new or different: it then runs again

local CONDITIONALS = {
    "help", "harm", "dead", "exists", "party", "raid", "unithasvehicleui",
    "combat", "stealth", "mounted", "flying", "swimming", "indoors", "outdoors", "resting",
    "channeling", "group", "group:party", "group:raid", "pet", "flyable", "advflyable",
    "petbattle", "pvpcombat", "vehicleui", "canexitvehicle", "possessbar", "overridebar",
    "extrabar", "bonusbar", "cursor", "shapeshift", "modifier",
    "mod:shift", "mod:ctrl", "mod:alt", "btn:1", "button:2",
    "form:1", "stance:1", "spec:1", "talent:1/1", "known:Attack", "equipped:Shields", "worn:Shields",
    "actionbar:1", "bar:1", "house:inside",
}

local API = {
    "CreateMacro", "EditMacro", "DeleteMacro", "GetMacroInfo", "GetNumMacros", "SecureCmdOptionParse",
    "GetBuildInfo", "GetSpellInfo", "IsSpellKnown", "IsPlayerSpell", "GetSpellTexture",
    "GetNumSpellTabs", "GetSpellTabInfo", "GetSpellBookItemName", "UnitFullName", "GetUnitName",
    "C_Spell", "C_SpellBook", "C_AddOns", "C_Timer", "C_Item", "C_Macro",
    "SecureCmdList", "hash_SlashCmdList", "MAX_ACCOUNT_MACROS", "MAX_CHARACTER_MACROS",
}

-- The game itself names some parts of other addons' windows (a template's "$parentText"), and those
-- count as the game's. A frame that sits inside another addon's named frame is left out too.
local function insideAddonFrame(object)
    if type(object) ~= "table" or type(rawget(object, 0)) ~= "userdata" then return false end
    for _ = 1, 20 do
        local ok, parent = pcall(object.GetParent, object)
        if not ok or type(parent) ~= "table" then return false end
        local named, name = pcall(parent.GetName, parent)
        if named and type(name) == "string" then
            local checked, secure = pcall(issecurevariable, name)
            if checked and not secure then return true end
        end
        object = parent
    end
    return false
end

-- The functions and objects this game defines, for the script checker (so a script that calls an
-- invented function is caught before it is installed). Only names the game itself defined are
-- recorded: issecurevariable is false for anything another addon added, so installed addons never
-- appear in the result.
local function scriptApi()
    local names, members = {}, {}
    for key, value in pairs(_G) do
        local kind = type(value)
        if type(key) == "string" and key:match("^[%a_][%w_]*$") and (kind == "function" or kind == "table") then
            local ok, secure = pcall(issecurevariable, key)
            if ok and secure and not insideAddonFrame(value) then
                names[#names + 1] = key
                if kind == "table" and key:match("^C_") then
                    local fields = {}
                    for field, item in pairs(value) do
                        if type(field) == "string" and type(item) == "function" then fields[#fields + 1] = field end
                    end
                    table.sort(fields)
                    members[key] = fields
                end
            end
        end
    end
    table.sort(names)
    return { names = names, members = members, loadstring = type(loadstring) }
end

local function parse(opts)
    local ok, action, target = pcall(SecureCmdOptionParse, opts)
    if not ok then return "ERROR" end
    return tostring(action) .. (target and ("@" .. tostring(target)) or "")
end

local function runProbe()
    local out = { format = FORMAT, time = date("%Y-%m-%d %H:%M:%S"), conditionals = {}, api = {}, slash = {} }
    local version, build, bdate, toc, localized, btype = GetBuildInfo()
    out.build = { version = version, build = build, date = bdate, toc = toc, localized = localized, buildType = btype }

    local seen = {}
    for k, v in pairs(_G) do
        if type(k) == "string" and type(v) == "string" and k:match("^SLASH_") and v:sub(1, 1) == "/" then
            seen[v:lower()] = true
        end
    end
    for cmd in pairs(seen) do out.slash[#out.slash + 1] = cmd end
    table.sort(out.slash)
    if SecureCmdList then  -- the secure (macro-only) command handlers, by internal name
        out.secure = {}
        for name in pairs(SecureCmdList) do out.secure[#out.secure + 1] = name end
        table.sort(out.secure)
    end

    -- Each token is tested positively and negated, against a made-up control token.
    -- A real conditional gives opposite answers for the pair; an unknown one is
    -- compared against the control to tell "false right now" from "not supported".
    -- `both` = [X,noX]: contradictory for a real conditional (always N), but an unknown
    -- conditional is ignored by the parser (treated as true), so it stays Y. This
    -- separates "supported" from "unknown" regardless of current game state.
    local function test(token)
        return { pos = parse("[" .. token .. "] Y; N"), neg = parse("[no" .. token .. "] Y; N"),
                 both = parse("[" .. token .. ",no" .. token .. "] Y; N") }
    end
    out.control = test("zzbogus")
    for _, token in ipairs(CONDITIONALS) do out.conditionals[token] = test(token) end
    out.targets = {}
    for _, unit in ipairs({ "player", "target", "focus", "mouseover", "pet", "cursor", "none", "party1", "targettarget" }) do
        out.targets[unit] = parse("[@" .. unit .. "] Y")
    end

    for _, name in ipairs(API) do out.api[name] = type(_G[name]) end
    out.script = scriptApi()
    return out
end

function MacroForge_Probe()
    MacroForgeProbe = runProbe()
    print(("|cff66ccffMacroForge:|r probe done (build %s, toc %s): %d slash commands, %d conditionals, %d game functions for scripts. The game saves it when you /reload, log out or exit; the PC watcher then picks it up (without it, run `python macroforge.py report`)."):format(
        tostring(MacroForgeProbe.build.version), tostring(MacroForgeProbe.build.toc),
        #MacroForgeProbe.slash, #CONDITIONALS, #MacroForgeProbe.script.names))
end

-- Is the saved result from this very build, made by this version of the probe?
local function upToDate()
    local version, build = GetBuildInfo()
    local saved = MacroForgeProbe
    local made = type(saved) == "table" and saved.format == FORMAT and saved.build
    return type(made) == "table" and made.version == version and made.build == build
end

-- After a game update, probe while logging out or reloading: the game writes the saved variables right
-- after this event, and nobody notices the moment it takes. If anything goes wrong the old result stays.
local watcher = CreateFrame("Frame")
watcher:RegisterEvent("PLAYER_LOGOUT")  -- also fires on /reload and when the game is closed normally
watcher:SetScript("OnEvent", function()
    pcall(function()
        if upToDate() then return end
        local result = runProbe()
        if #result.script.names > 0 then MacroForgeProbe = result end
    end)
end)
