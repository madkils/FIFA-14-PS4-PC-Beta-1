// SPDX-License-Identifier: GPL-2.0-or-later
// fifa14: a GRAPHICS category in the game's own settings screens (resolution, antialiasing, window
// mode, FPS limit, quit).
//
// Those screens are data driven: they ask native functions (GetCategoriesIDs, GetCategoryNames,
// GetCategorySettingsIDs, GetSettingDescription, GetChoiceListIDs, GetChoiceListDisplayStrings,
// Get/Set/GetDefaultSettingValue, GetSettingsImgAssetPath) for everything they show, and those
// forward to one settings service object through its virtual table. The port puts its own
// functions in that table: they add category 20 with settings 200.. and pass everything else to
// the game's. The service pointers and table offsets come from scripts/fifa14_settings_sites.py
// (BB_FIFA_SETTINGS_SITES). Choices are saved in fifa14-launcher.ini (BB_FIFA_LAUNCHER_INI), read
// by the launcher at the next start; the window mode changes at once, quit closes the game.
#pragma once

namespace Fifa14SettingsUi {
/// Starts a thread that hooks the settings service once the game has created it.
void Init();

/// The same options for the port's own menu (L3+R3): true once the launcher's ini is known.
bool Available();
int OptionCount();
const char* OptionTitle(int option);
const char* OptionDescription(int option);
bool OptionIsAction(int option); ///< quit: choice 1 closes the game
int ChoiceCount(int option);
const char* ChoiceLabel(int option, int choice);
int Current(int option);
/// As if chosen in the game's screen: saved to the ini, window mode at once, quit closes.
void Choose(int option, int choice);

/// The window thread asks this every frame: -1 nothing, 0 to a window, 1 to fullscreen.
int TakeFullscreenRequest();
} // namespace Fifa14SettingsUi
