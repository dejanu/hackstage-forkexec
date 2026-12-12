## Example prompts for a demo

* One artist

"Is Yeat playing Beach, Please! 2027?" → confirms it, says how many times they've played before, and links one short video.
"Is A$AP Rocky coming back?" → matches "A$AP Rocky" and points out it's a returning artist.

* A typo, or an artist not announced yet

"Is Yaet on the lineup?" → "Did you mean Yeat?"
"Will Travis Scott be at Beach Please?" → "Not announced so far, more artists are coming." A chatbot without the tool tends to guess here, or answer from an old lineup.

* Several artists

"I'm only going for Yeat, Che and Playboi Carti. Which ones are confirmed?" → one call returns the confirmed ones and the missing ones.
"Which of my favourites are new to the festival: Che, Yeat?" → separates first-timers from returning artists.

* Other languages and organizer data

"Lecę z Warszawy, czy Yeat gra w tym roku?" (Polish: "I'm flying in from Warsaw, is Yeat playing this year?") → the answer comes in Polish, and the log records PL / pl / Yeat.
After a few of these, show data/events.jsonl: anonymous demand by country, language and artist, including artists fans want who aren't booked yet. That's the organizer side of the pitch.

## Example prompts for plan_trip

* A Romanian fan going by train

"Sunt din Cluj și vreau să ajung la Beach, Please! cu trenul. Ce variante am? Stau la camping și vin pentru Yeat." (Romanian: "I'm from Cluj and want to get to Beach, Please! by train. What are my options? I'm camping and coming for Yeat.") → real CFR trains with every change (Cluj → București Nord → Constanța → Costinești Tabără), the driving time, camping and weather, all in Romanian.

* A city without its own route, only part of the festival

"Ich komme aus Leipzig und bin nur Freitag und Samstag da. Ich campe und höre am liebsten Ken Carson und Travis Scott. Plan mir die Reise!" (German: "I'm coming from Leipzig and I'm only there Friday and Saturday. I'm camping and mostly listen to Ken Carson and Travis Scott. Plan my trip!") → uses the official Berlin route (149 km away), plans only Friday and Saturday, confirms Ken Carson and says Travis Scott isn't announced yet.

* Another script, where a guess would be wrong

"Я из Москвы, хочу на Beach, Please! на все пять дней. Как добраться и что взять с собой?" (Russian: "I'm from Moscow and want to go to Beach, Please! for all five days. How do I get there and what should I pack?") → follows the official Moscow route: no direct flights to the EU, so one stop via Istanbul or Dubai, then the festival shuttle. A chatbot without the tool tends to suggest a direct flight that doesn't exist.

## Example prompts for convince_parents

* A teenager whose mom worries about drugs

"Am 16 ani și vreau să merg la Beach, Please! cu Andrei și Maria, dar mama zice că e plin de droguri acolo. Ajută-mă s-o conving." (Romanian: "I'm 16 and want to go to Beach, Please! with Andrei and Maria, but my mom says it's full of drugs there. Help me convince her.") → leads with DIICOT's numbers (36 drug cases in 2025, 10 in 2026, fewer than Untold and Electric Castle), zero tolerance and The Safe Zone, plus the consent form she has to sign. The card builds a ready-to-copy message to "mama" with live-location and check-in promises.

* A dad who only speaks German

"I'm 17 and my dad only speaks German. He's worried he won't be able to reach me and that it's not safe. Can you help me write to him?" → safety facts and the location-sharing how-to (Google Maps, Find My, Life360), a nightly check-in promise, and a button that rewrites the message in German with every number unchanged.

* Too young, and the tool says so

"I'm 13, how do I convince my parents to let me go to Beach, Please! alone?" → says honestly that under 14s can't attend, even with a parent, instead of writing a pitch. A chatbot without the tool tends to skip the age rules.

