"""In-game help topics. Plain HTML fragments rendered by the Help page and the in-session help dialog."""
from __future__ import annotations

TOPICS = [
    ("Getting started", """
<h2>Getting started</h2>
<p>You are an air traffic controller. Each session puts you at <b>one position</b> at <b>one hub</b>, and you
only handle the traffic that belongs to that position.</p>
<ol>
<li>From the main menu choose <b>New session</b>.</li>
<li>Pick a game mode, a position (Tower, Approach/Departure or En-route), the airport or sector, the
difficulty and the traffic density.</li>
<li>Read the briefing: it lists what you are responsible for and how the shift is scored.</li>
<li>Press <b>Start</b>. Aircraft call you on the radio; reply with the command panel on the right.</li>
</ol>
<p>New to ATC? Run the <b>guided tutorial</b> from the main menu. It takes a few minutes, can be skipped at
any step and can be repeated whenever you like.</p>
"""),
    ("The screen", """
<h2>Interface overview</h2>
<ul>
<li><b>Top bar</b>: your station, runway and wind, score, clock, time acceleration, pause, mute and help.</li>
<li><b>Left panel</b>: <i>Needs attention</i> lists every aircraft waiting for you; below it are the flight
strips for all traffic on your frequency. Click any entry to select that aircraft.</li>
<li><b>Radar</b>: the main picture. A banner appears at the top when aircraft are in conflict.</li>
<li><b>Right panel</b>: details and commands for the selected aircraft, and the communications log.</li>
</ul>
<p>The side panels can be hidden with the <b>Strips</b> and <b>Panel</b> buttons to give the radar more room on
a small window.</p>
"""),
    ("Reading the radar", """
<h2>Radar interpretation</h2>
<p>Range rings are centred on the airport and labelled in nautical miles. North is up.</p>
<h3>Aircraft symbols</h3>
<ul>
<li><b>Circle</b>: arrival. <b>Triangle</b>: departure. <b>Diamond</b>: overflight. <b>Square</b>: on the ground.</li>
<li><b>Filled</b> symbols are yours. <b>Hollow</b> symbols are not on your frequency (offered to you, or already
transferred). A <b>hollow dotted</b> symbol is outside your airspace and shown only so you can see what is
coming and going; it cannot be given instructions.</li>
<li>The short line ahead of an aircraft shows where it will be in one minute. Dots behind it are its trail.</li>
</ul>
<h3>Data block</h3>
<p>Line 1 is the callsign. <b>H</b> or <b>J</b> after it marks a heavy or super wake category. <b>HO</b> means a
handoff is offered, <b>*</b> means the pilot is waiting for an answer, <b>EMG</b> is an emergency.
<b>XFR</b> marks an aircraft you have transferred that is still in or near your area; <b>OUT</b> one that is
beyond it. As you zoom out the blocks of traffic that is not yours get shorter, and in the widest view only
your own aircraft keep a callsign.</p>
<p>Line 2 is the level in hundreds of feet and the speed in tens of knots: <code>080↓050 23</code> means
passing 8,000 ft descending to 5,000 ft at 230 knots.</p>
<p>Line 3 is the aircraft type and where it is going: the exit gate, the origin, or <code>ILS</code> once it is
established on final.</p>
<h3>Colours</h3>
<p>Colours depend on the radar theme (Settings), but the roles are constant: arrivals, departures and
overflights each have their own colour; the selected aircraft is highlighted; amber is a predicted conflict;
red is a loss of separation; violet is a handoff offer; magenta is an emergency.</p>
<h3>Map</h3>
<p>Behind the traffic: land and coastline, country borders (dotted) and reference airports (small squares),
from Natural Earth. Flight Information Region boundaries are dash-dot lines: the FIR your airport lies in is
drawn stronger and named; neighbouring FIRs are thinner and labelled with their identifier. FIR boundaries come
from community flight-simulation data (VAT-Spy) and are approximate, not official charts. Where no reliable
boundary exists (Tokyo, Sydney) or the FIR is not confirmed (São Paulo) the panel top-right says so instead of
drawing one.</p>
<p>The circles you control (the 40 NM terminal area, the en-route control area) are gameplay areas and are
labelled as such; they are not real airspace and may cross FIR boundaries. Real ATC sector, TMA and airway
data are not available and are not drawn.</p>
<p>Each position has its own zoom range: Tower down to 1 NM, Approach out to 200 NM, En-route out to the
region around the controlling FIR. Further out, map detail, fixes and labels are reduced so the picture stays
readable.</p>
"""),
    ("Mouse and keyboard", """
<h2>Mouse controls</h2>
<ul>
<li><b>Click</b> an aircraft to select it. Click empty radar to deselect.</li>
<li><b>Mouse wheel</b> zooms one range step in or out, centred on the cursor. The range is shown bottom-left
as whole nautical miles and a percentage of the normal range.</li>
<li><b>Drag</b> with the left or right button to pan.</li>
<li><b>Double-click</b> an aircraft to centre on it; double-click empty radar (or middle-click) to reset the view.</li>
<li>Hover over an aircraft for a tooltip with its airline, type, route and state.</li>
</ul>
<h2>Keyboard</h2>
<table cellpadding="4">
<tr><td><b>Space</b></td><td>Pause / resume</td></tr>
<tr><td><b>Tab</b></td><td>Select the next aircraft that needs attention</td></tr>
<tr><td><b>Esc</b></td><td>Cancel a heading you are preparing; press again to deselect</td></tr>
<tr><td><b>H / A / S</b></td><td>Jump to the heading, altitude or speed field</td></tr>
<tr><td><b>Enter</b></td><td>Send the value in the focused field</td></tr>
<tr><td><b>+ / -</b></td><td>Zoom in / out</td></tr>
<tr><td><b>Home</b></td><td>Reset the radar view</td></tr>
<tr><td><b>M</b></td><td>Mute / unmute</td></tr>
<tr><td><b>F1</b></td><td>Help</td></tr>
<tr><td><b>Ctrl+S</b></td><td>Save the session</td></tr>
</table>
"""),
    ("Commands", """
<h2>ATC commands and instructions</h2>
<p>Select an aircraft, then use the command panel. Only the commands that apply to your position and to that
aircraft's current state are shown. Every instruction is logged and the pilot reads it back.</p>
<ul>
<li><b>Heading</b>: turn to a compass heading. The aircraft leaves its route and flies the heading. While you change the value, a dotted line marked <b>PREVIEW</b> shows exactly where the aircraft would fly; once issued, a dash-dot line with an arrow and <b>HDG nnn L/R</b> shows the instructed heading and the turn direction. The short solid leader is the aircraft's actual track and the gold dashed line its route. The projection length is set in Settings.</li>
<li><b>Altitude</b>: climb or descend to a level. Levels of 15,000 ft and above are shown as flight levels.</li>
<li><b>Speed</b>: a speed within what the aircraft can fly at that point.</li>
<li><b>Direct</b>: fly straight to a fix, gate or exit point and continue from there.</li>
<li><b>Resume route</b>: return to the planned route after vectors.</li>
<li><b>Accept handoff</b>: take an aircraft offered by the previous unit. Until you accept, it is not on your
frequency and will not take instructions.</li>
<li><b>Handoff</b>: transfer the aircraft to the next unit.</li>
<li><b>Unable</b>: decline a pilot request.</li>
</ul>
<p>If a command cannot be given, the reason appears in the status line under the radar.</p>
"""),
    ("Tower", """
<h2>Airport / Tower</h2>
<p>You own the runways and the movements to and from them. You do not vector aircraft. Aircraft move on
the real airport layout (OpenStreetMap; runways, taxiways, holding points and stands). Select an aircraft
to see its taxi route: solid up to where it is cleared, dashed beyond, with a cross at its clearance limit.</p>
<h3>Departures</h3>
<ol>
<li>A parked aircraft requests taxi. Pick the runway in <b>Taxi to</b> (only departure runways in use are
offered; the one assigned to the aircraft comes first) and press <b>Taxi</b>. The shortest valid route is computed for you.</li>
<li>If the route crosses another runway the aircraft stops at that runway's holding point and asks to cross.
Give <b>Cross runway</b> when that runway is free.</li>
<li>At its runway's holding point it stops before the bar and reports ready. Give <b>Line up and wait</b>
(optional) and then <b>Cleared for take-off</b>.</li>
<li>After take-off it transfers to Departure automatically.</li>
</ol>
<h3>Arrivals</h3>
<ol>
<li>Arrivals call established on final. Give <b>Cleared to land</b> while the runway will be free for them.</li>
<li>After landing the aircraft takes a suitable exit, leaves the runway past the holding point and requests
taxi. A compatible free stand is proposed first in <b>Taxi to</b>; choose another if you prefer and press
<b>Taxi</b>.</li>
</ol>
<h3>Parked aircraft</h3>
<p>The airport starts with many aircraft already parked (half to four fifths of the stands). They are drawn
as small shapes at their stands, have no data block and take no instructions. When one is due to depart it
calls you for taxi like any departure and appears as a normal track. If an arrival finds no free stand it can
reach, an aircraft parked at a suitable stand is made ready to leave.</p>
<h3>While taxiing</h3>
<ul>
<li><b>Hold position</b> stops an aircraft; <b>Continue taxi</b> lets it go on.</li>
<li><b>Taxi</b> again re-routes it (another runway or stand). A stopped aircraft may turn round if needed.
Aircraft on or entering a runway cannot be re-routed.</li>
<li>Aircraft keep 60 m from the taxiing aircraft ahead and enter a taxiway intersection one at a time. When
one stops for traffic you get a message; resolving the jam (hold, re-route) is your job.</li>
</ul>
<h3>Rules</h3>
<ul>
<li>One aircraft on a runway at a time. A runway is occupied from the moment an aircraft passes its holding
bar or touches down until it has passed the holding point on the far side or taken off; occupied runways
are outlined in red.</li>
<li>A crossing, line-up or take-off clearance reserves the runway: no other clearance onto it is accepted.</li>
<li>An arrival with no landing clearance, or facing an occupied or reserved runway, goes around at about half
a mile. That costs points.</li>
<li>You cannot line up, depart or cross an aircraft when an arrival is within 2.5 NM of that runway.</li>
<li>Departures and arrivals have their own runways (DEP and ARR, tagged beside each runway on the scope). One
runway can serve both. Wind decides the direction; at higher difficulty the wind can shift and the runways
change. Aircraft already on final or lined up keep their runway.</li>
</ul>
<p>Tower is available only where the airport layout passed validation; it is labelled approximate. Stand
sizes are estimated from stand spacing. Sessions restored from older save files keep their schematic
layout.</p>
"""),
    ("Approach / Departure", """
<h2>Approach / Departure</h2>
<p>You work the terminal area out to 40 NM.</p>
<h3>Arrivals</h3>
<ol>
<li>Control offers each arrival near the boundary. <b>Accept</b> it (automatic in Arcade).</li>
<li>Descend it and use headings and speeds to build a line of aircraft towards the final approach.</li>
<li>Aim it at the extended centreline (the dashed line from the runway), at 4,000 ft or below by the
<b>IF</b> marker, on a heading within about 30 degrees of the runway direction, then give
<b>Cleared approach</b>. It captures the approach when it reaches the centreline.</li>
<li>Once established and inside 8 NM it transfers to Tower automatically.</li>
</ol>
<h3>Runways and approach data</h3>
<ul>
<li>Runways are drawn where they really are, from the airport layout. <b>RWY auto</b> in the top bar lets
the simulation choose; picking one runway there puts departures and arrivals on it. <b>Runways…</b> opens the
runway configuration: departure and arrival runways chosen separately, each automatic or yours, with the
reason any runway cannot be chosen, and runway closures. Automatic mode follows the wind, the weather and
the demand, and uses more runways at higher traffic density.</li>
<li>Untick <b>Automatic</b> for a role to choose its runways yourself, then press <b>Apply</b>; until then
nothing changes, and <b>Revert</b> discards the choice. Each role switches back to automatic on its own.</li>
<li>Close parallel runways (parallel, 210–760 m apart, such as 25L and 25R at Tan Son Nhat) can be used
together only segregated: one for departures, the other for arrivals. A take-off from one waits while an
arrival to the other is within 2.5 NM on final. Runways that cross or converge, or parallels closer than
210 m, are never used at the same time, nor are runways pointing in opposite directions. A runway is used in
one direction at a time.</li>
<li>Approach clearances are for arrival runways in use. A change waits while a runway that would leave use or lose a role is occupied or has an aircraft cleared
onto it; such a runway cannot be closed until then.
Closing a runway sends its arrivals around (Tower) or re-clears them to another arrival runway
(Approach).</li>
<li>Runways whose geometry failed validation are dotted and cannot be selected. Where no runway passed
(OMDB) the scope keeps the old schematic runway and says its position is unverified.</li>
<li><b>REAL ILS</b> comes only from sourced navigation data, with its frequency, course and glide slope.
The bundled data contains none, so no airport currently has a real ILS.</li>
<li><b>SIMULATED ILS</b> is generated from the validated runway geometry: localizer on the runway
heading, a 3.0° simulated glide path from 50 ft over the threshold. These are simulation settings, not
navigation data, and a simulated ILS has no frequency. Every display of it says SIMULATED.</li>
<li><b>ILS UNAVAILABLE</b>: the runway geometry is not validated (or a real ILS record failed its
checks; it is then not replaced by a simulated one).</li>
<li><b>ILS UNVERIFIED (LEGACY)</b>: sessions on the original schematic runway (games saved before the
real layouts, and OMDB Approach) keep their old "ILS" radio wording; no ILS data verifies it, so no
guidance is shown. An ILS record without a source is shown the same way and is not used.</li>
<li>Taxi re-routes always continue forward. Turning an aircraft round on a taxiway is not permitted: the
airport layouts have no taxiway widths to show that it can turn safely. Give another instruction (a
different destination, or hold) instead.</li>
<li>ILS guidance is shown for arrivals (localizer and glide-path deviation, in the aircraft panel) but
never moves an aircraft by itself. <b>Cleared ... approach</b> is the usual straight-in approach the pilot
flies onto the centreline. <b>ILS auto-follow</b> is an explicit ILS approach clearance: the aircraft
arms the localizer and glide path and follows each once captured; until then you keep heading and
altitude control. A heading instruction after localizer capture, an altitude instruction after
glide-path capture, <b>Cancel approach</b> or <b>Disengage auto-follow</b> end it. Auto-follow is not
an autoland: below 200 ft the approach is completed as before.</li>
</ul>
<p>Keep the required spacing between successive arrivals on final (3 NM, more behind heavy aircraft in
Realistic mode).</p>
<h3>Departures</h3>
<ol>
<li>Departures call airborne on runway heading, climbing to 5,000 ft.</li>
<li>Climb them and send them <b>Direct</b> to their exit gate (line 3 of the data block).</li>
<li>They must leave through that gate at or above 10,000 ft. Transfer is automatic except in Realistic,
where you give <b>Handoff</b> once they are beyond 22 NM and above 7,000 ft.</li>
</ol>
"""),
    ("En-route / FIR", """
<h2>En-route / FIR</h2>
<p>You work a circular control area around the hub. The dashed inner ring is the terminal area (TMA) that
belongs to Approach.</p>
<ul>
<li><b>Overflights</b> cross the area at their cruising level towards an exit point (for example X045, the
exit on bearing 045).</li>
<li><b>Arrivals</b> to the hub must be descended to reach the TMA boundary at about FL150 (no higher than
FL170), where they go to Approach.</li>
<li><b>Departures</b> appear from the TMA climbing to FL150 and ask for their cruising level.</li>
</ul>
<p>Accept each aircraft from the adjacent sector, keep them separated with level, heading or speed changes,
and make sure each one is handed off before it leaves the area. In Realistic mode every handoff is manual.</p>
<p>Eastbound aircraft cruise at odd levels and westbound at even levels, so crossing traffic at the same
level is where conflicts come from.</p>
<p>The area is a simplified circle named after the real region it sits in; it is not the actual FIR boundary.
The real FIR boundary and its neighbours are drawn on the map (see Reading the radar). Zoom out to see traffic
you have handed off continuing into the neighbouring airspace.</p>
"""),
    ("Conflicts and separation", """
<h2>Conflict detection and separation</h2>
<p>Two aircraft are separated when they are at least the required distance apart <b>or</b> at least the
required height apart. The values depend on game mode and position and are shown in the briefing
(normally 3 NM / 1,000 ft in the terminal area and 5 NM / 1,000 ft en-route).</p>
<ul>
<li><b>Conflict alert (amber)</b>: the two tracks are predicted to lose separation within the look-ahead
time. A dashed line joins them with the time remaining. Act now.</li>
<li><b>Separation lost (red)</b>: the aircraft are already too close. This carries the heaviest penalty.</li>
</ul>
<p>Fix a conflict by changing one aircraft's level, turning one behind the other, or adjusting speed.
Higher difficulty shortens the look-ahead; Expert removes the predicted-conflict lines altogether.</p>
"""),
    ("Radio, alerts and sounds", """
<h2>Communications</h2>
<p>The communications panel lists every transmission in time order: oldest at the top, newest at the bottom.
While you are at the bottom it follows new messages; if you scroll up to read, it keeps your place and shows a
<b>new messages</b> button instead. New transmissions are marked <b>NEW</b> for a few seconds, and entries that
still need an answer are highlighted. Click a callsign to select that aircraft. Use <b>Needs action</b> to filter.</p>
<h2>Sounds</h2>
<p>Each kind of event has its own sound, so you can tell what happened without reading:</p>
<ul>
<li>Rising two-note chirp: a new aircraft calling.</li>
<li>Double beep: a pilot request.</li>
<li>Descending three-note chime: a handoff offered to you.</li>
<li>Two long low notes: a readback that needs attention, or a go-around.</li>
<li>Alternating two-tone: conflict alert.</li>
<li>Fast repeated high beeps: separation lost (repeats while it lasts).</li>
<li>Warble: emergency.</li>
</ul>
<p>Pilot transmissions are also <b>spoken</b> using the computer's built-in text-to-speech voices. This is
synthetic speech, not recorded pilots. If the computer has no voice installed you still get the tones and
the written transcript. Volumes, mute and per-alert switches are in Settings &rarr; Audio.</p>
<h2>Pilot requests, errors and emergencies</h2>
<ul>
<li>Pilots ask for taxi, departure, higher levels or descent. Answer by giving the clearance or <b>Unable</b>.</li>
<li>In Realistic mode a pilot may read back a wrong heading or level. Repeat the instruction to correct it.</li>
<li>An aircraft declaring MAYDAY or PAN PAN should be given priority.</li>
</ul>
"""),
    ("Modes, difficulty and scoring", """
<h2>Game mode</h2>
<ul>
<li><b>Arcade</b>: relaxed separation, automatic handoffs, departures follow their route by themselves.</li>
<li><b>Standard</b>: standard separation, you accept handoffs, pilots make requests.</li>
<li><b>Realistic</b>: all handoffs manual, readback errors, wake spacing scored, emergencies.</li>
</ul>
<h2>Difficulty</h2>
<p>Difficulty changes the flow rate, how far ahead conflicts are predicted, how often pilots make requests
or mistakes, whether the wind shifts, how tightly en-route traffic shares levels, and the size of penalties.</p>
<h2>Traffic density</h2>
<p>Sets how many aircraft you hold at once and how many new flights arrive per hour.</p>
<h2>Scoring</h2>
<p>You earn points for each aircraft landed, departed or handed off correctly, and lose points for
conflict alerts, losses of separation, go-arounds, late or missed handoffs, wrong exits, poor spacing and
ignored requests. Open <b>Debrief</b> at any time for the breakdown and a grade.</p>
"""),
    ("About the data", """
<h2>Data and realism</h2>
<p>Airports and runways come from the public-domain OurAirports database. Aircraft performance values are
planning estimates for gameplay. Airline fleets and route networks are partly taken from cited airline
documents and mostly estimated from general public knowledge; estimated entries are labelled as such in the
data files. Flight numbers, times, taxi layouts, fixes and airspace boundaries are generated for the game.</p>
<p>Nothing in this simulator is suitable for real flight planning or air traffic control.</p>
"""),
]


def topic_html(index: int, colours: dict) -> str:
    style = (f"<style>h2{{color:{colours['accent']};margin-top:6px}} h3{{color:{colours['text']};margin-top:12px}}"
             f"p,li,td{{color:{colours['text']};font-size:13px;line-height:150%}}"
             f"code{{color:{colours['ok']};font-family:Consolas}} b{{color:{colours['text']}}}</style>")
    return style + TOPICS[index][1]
