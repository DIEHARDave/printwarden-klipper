-- PrintWarden for HelixScreen.
--
-- PrintWarden (the server) watches prints through the camera and, with
-- printwarden-klipper on the printer, checks the bed before a print starts.
-- Without this plugin each failure alert reaches HelixScreen as a console
-- error line, and every line pops up on its own, so several alerts stack;
-- the bed check is a web-style action prompt.
--
-- This plugin takes both over. It holds a screen lease on printwarden-klipper
-- (printer.printwarden.screen); while it lasts the plugin sends no action
-- prompt, and the server hands its alerts to printer.printwarden.alert
-- instead of the console. The plugin shows them in one PrintWarden screen,
-- where a new alert replaces the one before. If HelixScreen stops, the lease
-- runs out within LEASE seconds and the web prompt and console lines are
-- back.

local OBJECT = "printwarden"
local CLIENT = "helixscreen"
local LEASE = 300            -- seconds
local RENEW_MS = 240000      -- renew before it runs out

local KIND_NONE, KIND_ALERT, KIND_HOLD = 0, 1, 2

local s_title = helix.subject.string("title", "")
local s_text = helix.subject.string("text", "")
local s_note = helix.subject.string("note", "")
local s_severity = helix.subject.int("severity", 1)
local s_close_label = helix.subject.string("close_label", "Close")
local s_show_resume = helix.subject.int("show_resume", 0)
local s_show_cancel = helix.subject.int("show_cancel", 0)
local s_show_start = helix.subject.int("show_start", 0)
local s_show_ignore = helix.subject.int("show_ignore", 0)

local generation = 0         -- bumps on every restart, so stale async work stops
local subscription = nil
local lease_timer = nil
local claim_queued = false
local recheck_queued = false
local status = {}            -- {printwarden = {...}, print_stats = {...}}

local dialog = nil           -- the overlay handle
local kind = KIND_NONE       -- what the dialog shows
local alert_id = nil         -- the alert shown (or dismissed)
local hold_since = nil       -- gate_since of the hold shown (or dismissed)
local ignored_id = nil       -- the alert "Not a failure" was sent for

local function trim(s)
    if type(s) ~= "string" then return "" end
    return (s:gsub("^%s+", ""):gsub("%s+$", ""))
end

-- helix.moonraker.call answers with the result on some builds and the whole
-- JSON-RPC message on others.
local function unwrap(res)
    if type(res) == "table" and type(res.result) == "table" then return res.result end
    return res
end

local function gcode(script)
    local ok, err = helix.gcode(script)
    if not ok then
        helix.ui.toast(tostring(err or "Command failed"), "error")
        return false
    end
    return true
end

local function pw() return status[OBJECT] or {} end

local function print_state()
    return (status.print_stats or {}).state or ""
end

-- Lease ---------------------------------------------------------------------------

local function set_lease(lease)
    local res, err = helix.moonraker.call("printer.printwarden.screen",
        { client = CLIENT, lease = lease })
    if res == nil then return false, err end
    return true
end

local function claim()
    claim_queued = false
    local ok, err = set_lease(LEASE)
    if not ok then helix.log.warn("screen lease failed: " .. tostring(err)) end
end

-- Claimed from a timer, not from inside the status callback.
local function queue_claim()
    if claim_queued then return end
    claim_queued = true
    helix.timer.after(10, claim)
end

-- Clearing the alert on the printer: the next status update then has none, and
-- a restarted plugin doesn't show it again.
local function clear_alert(id)
    if id == nil then return end
    local res, err = helix.moonraker.call("printer.printwarden.alert", { clear = tostring(id) })
    if res == nil then helix.log.warn("clearing the alert failed: " .. tostring(err)) end
end

-- The dialog ----------------------------------------------------------------------

local function buttons()
    local paused = print_state() == "paused"
    local a = pw().alert
    local hold = kind == KIND_HOLD
    s_show_start:set(hold and 1 or 0)
    s_show_resume:set((not hold and paused) and 1 or 0)
    s_show_cancel:set((hold or paused or print_state() == "printing") and 1 or 0)
    local can_ignore = not hold and type(a) == "table" and a.id ~= ignored_id
        and trim(pw().server) ~= "" and trim(pw().printer_name) ~= ""
    s_show_ignore:set(can_ignore and 1 or 0)
    s_close_label:set(hold and "Later" or "Close")
end

local function close_dialog()
    local d = dialog
    dialog, kind = nil, KIND_NONE
    if d then d.close() end
end

local function on_close(how)
    if how ~= "user" then return end
    -- Back arrow: like Close (an alert) or Later (the hold).
    if kind == KIND_ALERT then clear_alert(alert_id) end
    dialog, kind = nil, KIND_NONE
end

local function show(new_kind, title, text, note, severity)
    kind = new_kind
    s_title:set(title)
    s_text:set(text)
    s_note:set(note)
    s_severity:set(severity)
    buttons()
    -- One dialog: an alert arriving while one is up only changes its text.
    if dialog and dialog.is_open() then return end
    if dialog then dialog.close() end
    dialog = helix.ui.overlay("printwarden__alert", { on_close = on_close })
end

local function show_hold(p)
    hold_since = p.gate_since
    show(KIND_HOLD, "Check the bed",
        trim(p.gate_message) ~= "" and trim(p.gate_message) or "PrintWarden could not tell if the bed is clear.",
        "The print waits and nothing has moved or heated yet. Start it once the bed is clear, or cancel it.",
        1)
end

local function show_alert(a)
    alert_id = a.id
    local note
    if a.paused then
        note = "PrintWarden paused the print. Resume it if the print is fine, or cancel it."
    else
        note = "The print goes on. Cancel it if it has failed."
    end
    show(KIND_ALERT, trim(a.title) ~= "" and trim(a.title) or "PrintWarden",
        trim(a.text), note, a.severity == "error" and 2 or 1)
end

local function refresh()
    local p = pw()
    if helix.settings.get("own_dialog") ~= false and p.screen ~= CLIENT then queue_claim() end

    -- The bed check holding a print comes first: no print runs yet.
    if p.gate == "held" then
        if kind ~= KIND_HOLD and p.gate_since ~= hold_since then show_hold(p) end
        if kind == KIND_HOLD then buttons() end
        return
    end
    if kind == KIND_HOLD then close_dialog() end

    local a = p.alert
    if type(a) ~= "table" then
        if kind == KIND_ALERT then close_dialog() end
        return
    end
    local state = print_state()
    -- Dealt with somewhere else (Mainsail, the PrintWarden page, the printer):
    -- a paused alert ends once the print runs again or is over, and any alert
    -- ends once the print is over.
    local over = state == "complete" or state == "cancelled" or state == "standby"
    if (a.paused and state ~= "paused" and state ~= "") or over then
        if kind == KIND_ALERT then close_dialog() end
        if a.id == alert_id or kind == KIND_NONE then
            alert_id = a.id
            clear_alert(a.id)
        end
        return
    end
    if a.id ~= alert_id then
        show_alert(a)
    elseif kind == KIND_ALERT then
        buttons()
    end
end

-- Buttons -------------------------------------------------------------------------

helix.ui.on("close", function()
    if kind == KIND_ALERT then clear_alert(alert_id) end
    close_dialog()
end)

helix.ui.on("resume", function()
    local id = alert_id
    if gcode("RESUME") then
        clear_alert(id)
        close_dialog()
    end
end)

helix.ui.on("start", function()
    if gcode("PRINTWARDEN_BED_OK") then close_dialog() end
end)

helix.ui.on("cancel", function()
    if kind == KIND_HOLD then
        if gcode("PRINTWARDEN_CANCEL") then close_dialog() end
        return
    end
    local id = alert_id
    helix.ui.confirm("Cancel the print?", "The print stops and can't be resumed.", {
        severity = "error",
        confirm_text = "Cancel print",
        on_confirm = function()
            if gcode("CANCEL_PRINT") then
                clear_alert(id)
                close_dialog()
            end
        end,
    })
end)

local function url_part(s)
    return (tostring(s):gsub("[^%w%-%._~]", function(c) return string.format("%%%02X", c:byte()) end))
end

-- "Not a failure": the server stops alerting for the rest of this print, like
-- the button on the PrintWarden page. The print stays as it is.
helix.ui.on("ignore", function()
    local p, id = pw(), alert_id
    local server = trim(p.server):gsub("/+$", "")
    local res, err = helix.http.post(server .. "/api/printers/" .. url_part(p.printer_name) .. "/ignore",
        { headers = { ["Content-Type"] = "application/json" }, body = "{}", timeout_ms = 8000 })
    if not res or res.status ~= 200 then
        helix.ui.toast("PrintWarden did not answer: " .. tostring(err or (res and ("HTTP " .. res.status))), "error")
        return
    end
    ignored_id = id
    helix.ui.toast("No more PrintWarden alerts for this print", "success")
    if print_state() == "paused" then
        buttons()            -- still paused: Resume stays
    else
        clear_alert(id)
        close_dialog()
    end
end)

-- Start and stop ------------------------------------------------------------------

local function stop()
    generation = generation + 1
    if subscription then subscription:cancel() end
    if lease_timer then lease_timer:cancel() end
    subscription, lease_timer, claim_queued, recheck_queued = nil, nil, false, false
    close_dialog()
end

local function merge(update, snapshot)
    if snapshot then status = {} end
    for obj, fields in pairs(update or {}) do
        local cur = status[obj] or {}
        if type(fields) == "table" then
            for k, v in pairs(fields) do cur[k] = v end
        end
        status[obj] = cur
    end
end

-- HelixScreen turns a JSON null into nil, and a nil field is missing from the
-- update, so an alert cleared on the printer (the PrintWarden page, a new print,
-- another screen) would stay here. Read the fields that can be null again after
-- each printwarden update; it changes rarely.
local NULLABLE = { "alert", "gate_since", "gate_message" }

local function recheck()
    recheck_queued = false
    local gen = generation
    local res = unwrap(helix.moonraker.query({ [OBJECT] = NULLABLE }))
    if gen ~= generation then return end
    local found = type(res) == "table" and (res.status or res) or {}
    local fields = found[OBJECT]
    if type(fields) ~= "table" then return end
    local cur = status[OBJECT] or {}
    for _, k in ipairs(NULLABLE) do cur[k] = fields[k] end
    status[OBJECT] = cur
    refresh()
end

local function queue_recheck()
    if recheck_queued then return end
    recheck_queued = true
    helix.timer.after(10, recheck)
end

local function start()
    stop()
    if helix.settings.get("own_dialog") == false then
        set_lease(0)
        helix.log.info("off: PrintWarden uses the web prompt and the console")
        return
    end
    local gen = generation
    -- Klipper answers an object it doesn't have with an empty table.
    local res = unwrap(helix.moonraker.query({ [OBJECT] = { "version" } }))
    if gen ~= generation then return end
    local found = type(res) == "table" and (res.status or res) or {}
    if type(found[OBJECT]) ~= "table" or found[OBJECT].version == nil then
        helix.log.info("printwarden-klipper is not on this printer")
        return
    end
    helix.log.info("printwarden-klipper " .. tostring(found[OBJECT].version))
    subscription = helix.moonraker.subscribe({
        [OBJECT] = { "version", "gate", "gate_message", "gate_since", "screen", "alert", "server",
                     "printer_name" },
        print_stats = { "state" },
    }, function(update, snapshot)
        if gen ~= generation then return end
        merge(update, snapshot)
        refresh()
        if not snapshot and type((update or {})[OBJECT]) == "table" then queue_recheck() end
    end)
    claim()
    lease_timer = helix.timer.every(RENEW_MS, claim)
end

helix.settings.on_change("own_dialog", function() start() end)

-- A printer switch reloads every plugin; a Moonraker reconnect keeps it, so look
-- again when the connection comes back.
helix.printer.watch("connected", function(c)
    if c then start() end
end)

function on_unload()
    stop()
end

start()
