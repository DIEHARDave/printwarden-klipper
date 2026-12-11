-- Off-device test: runs helixscreen/printwarden/main.lua against a fake `helix` API.
--
--   lua tests/helixscreen_harness.lua [path to helixscreen/printwarden/]
--
-- Async calls of the real API return at once here. This proves the Lua runs and
-- what it shows and sends; it proves nothing about the XML or the real timing.

local dir = arg[1] or "helixscreen/printwarden"

local failures = 0
local function check(cond, msg)
    if cond then
        print("ok   " .. msg)
    else
        failures = failures + 1
        print("FAIL " .. msg)
    end
end

local function new_world(opts)
    opts = opts or {}
    local W = {
        subjects = {}, handlers = {}, gcodes = {}, calls = {}, toasts = {}, http_log = {},
        settings = { own_dialog = true }, timers = {}, after = {}, overlays = 0,
    }
    for k, v in pairs(opts.settings or {}) do W.settings[k] = v end

    local function subject(kind)
        return function(name, init)
            local s = { v = init }
            function s:get() return self.v end
            function s:set(v)
                if kind == "int" then assert(math.type(v) == "integer", name .. ": int set to " .. tostring(v)) end
                if kind == "string" then assert(type(v) == "string", name .. ": string set to " .. type(v)) end
                self.v = v
            end
            W.subjects[name] = s
            return s
        end
    end

    helix = {
        log = { debug = function() end, info = print, warn = print, error = print },
        subject = { int = subject("int"), string = subject("string") },
        ui = {
            on = function(name, fn) W.handlers[name] = fn end,
            toast = function(msg, sev) table.insert(W.toasts, (sev or "info") .. ": " .. msg) end,
            confirm = function(title, msg, o) W.confirm = { title = title, o = o } end,
            overlay = function(component, attrs)
                W.overlays = W.overlays + 1
                local h = { open = true }
                h.is_open = function() return h.open end
                h.close = function()
                    if h.open and attrs and attrs.on_close then attrs.on_close("plugin") end
                    h.open = false
                end
                h.user_close = function()
                    if h.open and attrs and attrs.on_close then attrs.on_close("user") end
                    h.open = false
                end
                W.dialog = h
                return h
            end,
        },
        settings = {
            get = function(k) return W.settings[k] end,
            on_change = function() end,
        },
        printer = { watch = function() end },
        moonraker = {
            call = function(method, params)
                table.insert(W.calls, method .. " " .. (params.lease and (params.client .. " " .. params.lease)
                    or ("clear=" .. tostring(params.clear))))
                return { jsonrpc = "2.0", id = 1, result = {} }
            end,
            query = function(want)
                local st = {}
                if opts.plugin ~= false then st.printwarden = W.query_pw or { version = "0.1.0" } else st.printwarden = {} end
                return { jsonrpc = "2.0", id = 1, result = { status = st } }
            end,
            subscribe = function(objects, fn)
                W.subscribed = objects
                W.sub_fn = fn
                return { cancel = function() W.cancelled = true end }
            end,
        },
        gcode = function(script) table.insert(W.gcodes, script); return true end,
        http = {
            post = function(url, o)
                table.insert(W.http_log, "POST " .. url)
                return { status = 200, body = "{\"ok\": true}" }
            end,
        },
        timer = {
            every = function(ms, fn) local t = { fn = fn, cancel = function() end }; table.insert(W.timers, t); return t end,
            after = function(ms, fn) local t = { fn = fn, cancel = function() end }; table.insert(W.after, t); return t end,
        },
    }
    W.push = function(update, snapshot) W.sub_fn(update, snapshot == true) end
    W.run_after = function()
        local list = W.after
        W.after = {}
        for _, t in ipairs(list) do t.fn() end
    end
    W.calls_with = function(prefix)
        local n = 0
        for _, c in ipairs(W.calls) do if c:sub(1, #prefix) == prefix then n = n + 1 end end
        return n
    end
    return W
end

local function load_plugin()
    on_unload = nil
    dofile(dir .. "/main.lua")
end

local PAUSED_ALERT = { id = 2, title = "Print paused: likely failure", text = "cube at 41%, failure score 52%",
                       severity = "error", kind = "paused", paused = true }
local WARN_ALERT = { id = 1, title = "Possible print failure", text = "cube at 40%",
                     severity = "warning", kind = "warning", paused = false }
local BASE = { version = "0.1.0", gate = "idle", gate_message = "", gate_since = 0, screen = "helixscreen",
               alert = nil, server = "http://10.0.1.206:8095", printer_name = "Snapmaker U1" }

local function copy(t, extra)
    local out = {}
    for k, v in pairs(t) do out[k] = v end
    for k, v in pairs(extra or {}) do out[k] = v end
    return out
end

-- 1. Start: lease claimed, subscribed, nothing shown.
do
    print("-- start")
    local W = new_world()
    load_plugin()
    check(W.calls_with("printer.printwarden.screen helixscreen 300") == 1, "lease claimed")
    check(#W.timers == 1, "lease renew timer")
    check(W.subscribed and W.subscribed.printwarden and W.subscribed.print_stats, "subscribed")
    W.push({ printwarden = copy(BASE), print_stats = { state = "printing" } }, true)
    check(W.overlays == 0, "no dialog without an alert")
end

-- 2. Alerts stack into one dialog: the warning, then the pause replaces it.
do
    print("-- alerts replace each other")
    local W = new_world()
    load_plugin()
    W.push({ printwarden = copy(BASE), print_stats = { state = "printing" } }, true)
    W.push({ printwarden = { alert = WARN_ALERT } })
    check(W.overlays == 1, "warning opens the dialog")
    check(W.subjects.title:get() == "Possible print failure", "warning title")
    check(W.subjects.severity:get() == 1, "warning severity")
    check(W.subjects.show_resume:get() == 0 and W.subjects.show_cancel:get() == 1, "printing: cancel, no resume")
    check(W.subjects.show_ignore:get() == 1, "not a failure offered")
    W.push({ printwarden = { alert = PAUSED_ALERT }, print_stats = { state = "paused" } })
    check(W.overlays == 1, "pause alert reuses the same dialog")
    check(W.subjects.title:get() == "Print paused: likely failure", "pause title")
    check(W.subjects.severity:get() == 2, "pause is an error")
    check(W.subjects.show_resume:get() == 1, "paused: resume offered")
    W.handlers.resume()
    check(W.gcodes[#W.gcodes] == "RESUME", "resume sends RESUME")
    check(W.calls_with("printer.printwarden.alert clear=2") == 1, "resume clears the alert")
    check(not W.dialog.is_open(), "dialog closed")
    W.push({ printwarden = { alert = PAUSED_ALERT }, print_stats = { state = "printing" } })
    check(W.overlays == 1, "same alert not shown again")
end

-- 3. Cancel asks first.
do
    print("-- cancel")
    local W = new_world()
    load_plugin()
    W.push({ printwarden = copy(BASE, { alert = PAUSED_ALERT }), print_stats = { state = "paused" } }, true)
    W.handlers.cancel()
    check(#W.gcodes == 0 and W.confirm and W.confirm.title == "Cancel the print?", "cancel asks")
    W.confirm.o.on_confirm()
    check(W.gcodes[1] == "CANCEL_PRINT", "confirmed cancel sends CANCEL_PRINT")
    check(not W.dialog.is_open(), "dialog closed")
end

-- 4. Resumed elsewhere: the dialog goes away and the alert is cleared.
do
    print("-- resumed elsewhere")
    local W = new_world()
    load_plugin()
    W.push({ printwarden = copy(BASE, { alert = PAUSED_ALERT }), print_stats = { state = "paused" } }, true)
    check(W.dialog.is_open(), "shown")
    W.push({ print_stats = { state = "printing" } })
    check(not W.dialog.is_open(), "closed after resume elsewhere")
    check(W.calls_with("printer.printwarden.alert clear=2") == 1, "alert cleared")
    -- A stale paused alert after a restart is not shown.
    local W2 = new_world()
    load_plugin()
    W2.push({ printwarden = copy(BASE, { alert = PAUSED_ALERT }), print_stats = { state = "cancelled" } }, true)
    check(W2.overlays == 0, "stale paused alert not shown")
end

-- 5. Close and the back arrow clear the alert; Not a failure tells the server.
do
    print("-- close, back, not a failure")
    local W = new_world()
    load_plugin()
    W.push({ printwarden = copy(BASE, { alert = WARN_ALERT }), print_stats = { state = "printing" } }, true)
    W.handlers.ignore()
    check(W.http_log[1] == "POST http://10.0.1.206:8095/api/printers/Snapmaker%20U1/ignore", "ignore posted")
    check(not W.dialog.is_open(), "printing: ignore closes the dialog")
    check(W.calls_with("printer.printwarden.alert clear=1") == 1, "and clears the alert")
    W.push({ printwarden = { alert = PAUSED_ALERT }, print_stats = { state = "paused" } })
    check(W.dialog.is_open() and W.overlays == 2, "next alert shows")
    W.dialog.user_close()
    check(W.calls_with("printer.printwarden.alert clear=2") == 1, "back arrow clears the alert")
    W.push({ print_stats = { state = "paused" } })
    check(W.overlays == 2, "not shown again")
end

-- 6. Bed check hold.
do
    print("-- bed check hold")
    local W = new_world()
    load_plugin()
    W.push({ printwarden = copy(BASE, { gate = "held", gate_message = "Something is on the bed.", gate_since = 100 }),
             print_stats = { state = "standby" } }, true)
    check(W.overlays == 1 and W.subjects.text:get() == "Something is on the bed.", "hold shown")
    check(W.subjects.show_start:get() == 1 and W.subjects.show_cancel:get() == 1, "start and cancel offered")
    check(W.subjects.show_ignore:get() == 0 and W.subjects.show_resume:get() == 0, "no ignore, no resume")
    W.handlers.close()
    check(not W.dialog.is_open(), "Later closes")
    W.push({ printwarden = { gate_message = "Something is on the bed." } })
    check(W.overlays == 1, "same hold not shown again")
    W.push({ printwarden = { gate = "idle" } })
    W.push({ printwarden = { gate = "held", gate_since = 200 } })
    check(W.overlays == 2, "new hold shown")
    W.handlers.start()
    check(W.gcodes[#W.gcodes] == "PRINTWARDEN_BED_OK", "start sends PRINTWARDEN_BED_OK")
    W.push({ printwarden = { gate = "held", gate_since = 300 } })
    W.handlers.cancel()
    check(W.gcodes[#W.gcodes] == "PRINTWARDEN_CANCEL" and W.confirm == nil, "hold cancel needs no confirm")
end

-- 7. Lease lost (Klipper restart): claimed again from a timer.
do
    print("-- lease reclaim")
    local W = new_world()
    load_plugin()
    W.push({ printwarden = copy(BASE, { screen = "" }), print_stats = { state = "standby" } }, true)
    check(#W.after == 1, "reclaim queued")
    W.push({ print_stats = { state = "standby" } })
    check(#W.after == 1, "queued once")
    W.run_after()
    check(W.calls_with("printer.printwarden.screen helixscreen 300") == 2, "reclaimed")
end

-- 8. No plugin on the printer, or the setting off.
do
    print("-- no printwarden-klipper / off")
    local W = new_world({ plugin = false })
    load_plugin()
    check(W.subscribed == nil and W.calls_with("printer.printwarden.screen") == 0, "nothing without the plugin")
    local W2 = new_world({ settings = { own_dialog = false } })
    load_plugin()
    check(W2.subscribed == nil, "off: no subscription")
    check(W2.calls_with("printer.printwarden.screen helixscreen 0") == 1, "off: lease handed back")
end

-- 9. Cleared on the printer (JSON null arrives as a missing field): read again, closed.
do
    print("-- cleared elsewhere")
    local W = new_world()
    load_plugin()
    W.push({ printwarden = copy(BASE, { alert = WARN_ALERT }), print_stats = { state = "printing" } }, true)
    check(W.dialog.is_open(), "shown")
    W.push({ printwarden = {} })
    check(W.dialog.is_open(), "an empty update alone changes nothing")
    W.query_pw = { gate_message = "", gate_since = 0 }   -- alert is null now
    W.run_after()
    check(not W.dialog.is_open(), "closed after reading the alert again")
    -- A print that goes on, then ends: its alert ends with it.
    local W2 = new_world()
    load_plugin()
    W2.push({ printwarden = copy(BASE, { alert = WARN_ALERT }), print_stats = { state = "printing" } }, true)
    W2.push({ print_stats = { state = "complete" } })
    check(not W2.dialog.is_open(), "closed when the print is over")
    check(W2.calls_with("printer.printwarden.alert clear=1") == 1, "and cleared")
end

print(failures == 0 and "ALL OK" or (failures .. " FAILED"))
os.exit(failures == 0 and 0 or 1)
