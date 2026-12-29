// SPDX-License-Identifier: GPL-2.0-or-later
// fifa14: stadium and ball of the next match, chosen in the in-game menu (also in the World Cup
// mode, whose own menus offer only the Maracana and the Brazuca).
//
// The game's match setup reads the developer settings STADIUM_ID / BALL_ID (from user.ini: the
// launcher's choice) and, when present, uses them instead of the stadium / ball of the match. The
// sites of those reads come from scripts/fifa14_match_sites.py (BB_FIFA_MATCH_SITES); while a
// stadium or ball is chosen here, the 5-byte calls there become `mov al, 1` / `mov eax, id`, and
// "game default" puts the original calls back. The names come from launcher/fifa14-assets.tsv
// (BB_FIFA_ASSETS).
#pragma once

#include <string>
#include <vector>

namespace Fifa14Match {
struct Choice {
    int id; // -1: game default
    std::string name;
};

/// True when the sites and the lists are known (FIFA 14 run by run-fifa14.sh).
bool Available();
const std::vector<Choice>& Stadiums();
const std::vector<Choice>& Balls();

/// Index into Stadiums() / Balls(); 0 is "game default".
int StadiumIndex();
int BallIndex();
void SetStadiumIndex(int index);
void SetBallIndex(int index);

/// BB_FIFA_MATCH_PICK=<stadium id>:<ball id> (tests): chosen as from the menu. Called once the
/// menu is set up (the game is loaded by then).
void ApplyStartupPick();
} // namespace Fifa14Match
