-- Request text is data in argv, never part of the AppleScript source.
on run argv
    set choices to {"Later", "Deny", "Approve"}
    if item 2 of argv is "short" then set choices to {"Later", "Deny"}
    set decision to display dialog (item 1 of argv) with title "Agentbox | HOST approval" buttons choices default button "Deny" cancel button "Later"
    return button returned of decision
end run
