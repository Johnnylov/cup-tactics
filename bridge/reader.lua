local directory = ...
local statePath = directory .. "/state-v11.json"
local pairPath = directory .. "/double-drink-round.txt"
local lastBody, lastPublish = nil, 0
local coinCap = 999
local activeAbilities = {}

local function valid(object)
    return object and object.IsValid and object:IsValid()
end

local function query(object, method, ...)
    if not valid(object) then return nil end
    local ok, result = pcall(object[method], object, ...)
    if ok then return result end
end

local function json(value)
    if value == nil then return "null" end
    local kind = type(value)
    if kind == "boolean" or kind == "number" then return tostring(value) end
    local escaped = value:gsub('[%z\1-\31\\"]', function(char)
        if char == '"' then return '\\"' end
        if char == '\\' then return '\\\\' end
        return string.format('\\u%04x', char:byte())
    end)
    return '"' .. escaped .. '"'
end

local function publish(body)
    local now = os.time()
    if lastBody == body and now == lastPublish then return end
    local pending = statePath .. ".next"
    local stream = assert(io.open(pending, "wb"))
    local written = stream:write('{"schema":1,"reader_version":47,"perspective":"player",', body, '}\n')
    if not stream:close() or not written then return end
    os.remove(statePath)
    if os.rename(pending, statePath) then lastBody, lastPublish = body, now end
end

local function visible(widget)
    return query(widget, "IsInViewport") == true and query(widget, "IsVisible") == true
end

local function open_hand(widget, cardAbilityActive)
    if query(widget, "IsVisible") ~= true or widget.bDiscardMode then return nil end
    if query(widget, "IsInViewport") ~= true then
        local tree = query(widget, "GetOuter")
        if not visible(query(tree, "GetOuter")) then return nil end
    end
    local enabled = query(widget, "GetIsEnabled")
    if enabled == true or (cardAbilityActive and enabled ~= false) then return widget end
end

local function ability_is_running(ability)
    return valid(ability) and ability.bIsActive == true and ability.bIsAbilityEnding ~= true
end

local function active_ability(className, directorAddress)
    local ability = activeAbilities[className]
    if ability_is_running(ability) then return ability end
    for _, candidate in ipairs(FindAllOf(className) or {}) do
        if ability_is_running(candidate) then
            local owner = candidate:GetOuter()
            if valid(owner) and owner:GetAddress() == directorAddress then
                activeAbilities[className] = candidate
                return candidate
            end
        end
    end
    activeAbilities[className] = nil
end

local function rule_fields(rule, description)
    local increase
    if rule.SkillItemID == 9 and description then
        increase = tonumber(description:gsub("＋", "+"):match("%+%s*(%d+)"))
    end
    return '"id":' .. json(rule.SkillItemID) .. ',"name":' .. json(rule.ItemName:ToString())
        .. ',"description":' .. json(description) .. ',"threshold_increase":' .. json(increase)
end

local function rule_choice(ability, progress, subsystem)
    if not ability then return nil end
    local choice = ability.WB_Choise
    local rule = ability["Fam Skill Data"]
    if not visible(choice) or not valid(rule) then return nil end

    local description
    local widget = ability.WB_Skill
    if valid(widget) and valid(widget.Dialogue) then
        local text = query(widget.Dialogue["00_Text_Main"], "GetText")
        if text then description = text:ToString() end
    end
    local cost = choice.UseMoney and choice.UseMoneyCount or 0
    local coins = progress.CurrentCoins
    local canRefresh = cost <= coins and query(choice.NavButtonLeft, "GetIsEnabled") ~= false
    local main, partner = subsystem.LastSuggestedFamSkill, subsystem.LastSuggestedFamSkillPartner
    local partnerJson = "null"
    if valid(main) and main.SkillItemID == rule.SkillItemID and valid(partner)
        and partner.SkillItemID ~= rule.SkillItemID
        and query(choice.HelpNav_FamTrick2, "IsVisible") == true then
        partnerJson = '{' .. rule_fields(partner) .. '}'
    end
    return '{' .. rule_fields(rule, description)
        .. ',"refresh_cost":' .. json(cost) .. ',"coins":' .. json(coins)
        .. ',"can_refresh":' .. json(canRefresh)
        .. ',"partner":' .. partnerJson .. '}'
end

-- These rules change the public offer, the wallet or the hand, while the
-- ordinary comparison of displayed alcohol with the current limits still holds.
local rulesWithOrdinarySettlement = {}
for _, name in ipairs({
    "酒后水", "水追", "water chaser", "地狱生命之水", "地狱烈酒", "hellspirytus",
    "混沌诡计", "混乱把戏", "chaos trick", "殊死一搏", "突然死亡", "骤死", "sudden death",
    "末日", "末日决战", "armageddon", "限制", "limit", "宿醉", "hangover",
    "诡计税", "酒诡税", "trick tax",
}) do
    rulesWithOrdinarySettlement[name] = true
end

local lastCallNames = {["终杯宣告"] = true, ["最后召唤"] = true, ["最后通牒"] = true, ["last call"] = true}
local blessingNames = {["梵的祝福"] = true, ["梵之祝福"] = true, ["femme's blessing"] = true,
    ["femme’s blessing"] = true}
local astaNames = {["阿斯塔龙舌兰"] = true, ["阿斯塔奎拉"] = true, ["astaquila"] = true, ["astarquila"] = true}

local function standard_cup_rules(subsystem)
    local lastCall, blessing = false, false
    local function check(rule)
        if not valid(rule) then return true end
        local id, name = rule.SkillItemID, rule.ItemName:ToString():lower()
        if lastCallNames[name] then lastCall = true end
        if blessingNames[name] then blessing = true end
        return id == 1 or id == 2 or id == 9 or id == 13 or lastCallNames[name] or blessingNames[name]
            or astaNames[name] or rulesWithOrdinarySettlement[name]
    end
    if not check(subsystem.CurrentFamSkill) then return false end
    local rules = subsystem.CurrentFamSkills
    for index = 1, #rules do
        if not check(rules[index]) then return false end
    end
    return true, lastCall, blessing
end

local function status_json(status)
    return '{"intoxication":' .. json(status.AlcoholCurrent) .. ',"limit":' .. json(status.AlcoholMax)
        .. ',"busted":' .. json(status.bBusted) .. '}'
end

local function item_slots(items, cards)
    local ok, count = pcall(function() return #items end)
    if not ok then return nil end
    local byName = {}
    for index = 1, count do
        local item = items[index]
        if valid(item) then byName[item:GetFullName()] = true end
    end
    local slots = {}
    for index = 1, #cards do
        local card = cards[index]
        if valid(card) and byName[card:GetFullName()] then
            slots[#slots + 1] = tostring(index)
        end
    end
    if count > 0 and #slots == 0 then return nil end
    return '[' .. table.concat(slots, ',') .. ']'
end

local extraDiscardWidget, extraHandWidget, handScanDelay = nil, nil, 0

local function discard_widget(cardsWidget)
    if visible(cardsWidget) and cardsWidget.bDiscardMode == true then return cardsWidget end
    if visible(extraDiscardWidget) and extraDiscardWidget.bDiscardMode == true then return extraDiscardWidget end
    extraDiscardWidget = nil
    if handScanDelay > 0 then
        handScanDelay = handScanDelay - 1
        return nil
    end
    handScanDelay = 4
    local openCount = 0
    extraHandWidget = nil
    for _, widget in ipairs(FindAllOf("BCS_HandCardsWidget") or {}) do
        if visible(widget) and widget.bDiscardMode == true then
            extraDiscardWidget = extraDiscardWidget or widget
        elseif open_hand(widget, false) then
            openCount = openCount + 1
            extraHandWidget = widget
        end
    end
    if openCount ~= 1 then extraHandWidget = nil end
    return extraDiscardWidget
end

local function discard_json(widget, cards)
    local selection = widget.DiscardSelection
    if not valid(selection) then return "null", nil, nil end
    local required, selected = query(selection, "GetRequiredCount"), query(selection, "GetSelectedCount")
    return '{"required":' .. json(required) .. ',"selected":' .. json(selected)
        .. ',"available_slots":' .. (item_slots(selection.AvailableItems, cards) or "null")
        .. ',"selected_slots":' .. (item_slots(selection.SelectedItems, cards) or "null") .. '}', required, selected
end

local function card_rank_status(card, rank, intoxication, limit, restriction)
    if type(rank) ~= "number" or type(intoxication) ~= "number" or type(limit) ~= "number"
        or card.bRequiredAlcoholIsPercentage
        or not restriction or restriction.RequiredAlcoholMultiplier ~= 1
        or restriction.RequiredAlcoholAddition ~= 0 then return nil end
    local thresholds = card.RankRequiredAlcohol
    if not thresholds then return nil end
    local offset = card.RankRequiredAlcoholMode == 1 and limit or 0
    local reached, nextThreshold
    for index = 0, math.min(3, rank, #thresholds - 1) do
        local threshold = thresholds[index + 1]
        if type(threshold) == "number" then
            threshold = math.max(0, offset + threshold)
            if intoxication < threshold then
                nextThreshold = threshold
                break
            end
            reached = index
        end
    end
    return reached, nextThreshold
end

local rescueCard = {[3] = true, [6] = true, [9] = true}

local function hand_json(subsystem, progress, cardsWidget, stage, playerStatus, restriction)
    local entries = {}
    local playable = {}
    local cards = progress.CurrentSkillItems
    local available = {}
    if stage == "cards" then
        local activatable = cardsWidget.ActivatableSkillDatas
        for index = 1, activatable and #activatable or 0 do
            local card = activatable[index]
            if valid(card) then available[card:GetFullName()] = true end
        end
    end

    for index = 1, #cards do
        local card = cards[index]
        if valid(card) then
            if card.bIsFaceDown then
                entries[#entries + 1] = '{"slot":' .. json(index) .. ',"face_down":true,"usable":false}'
            else
                local id = card.SkillItemID
                local rank = query(progress, "GetSkillRankByAsset", card)
                local canAssessOffer = stage == "offer" and rescueCard[id] == true
                local usable, offerUsable = false, nil
                if (stage == "cards" or canAssessOffer) and not card.bIsSealed then
                    local outReason = {}
                    local nativeUsable = query(subsystem, "CanUseTrick", card, outReason)
                    if canAssessOffer then
                        offerUsable = nativeUsable == true
                    elseif type(nativeUsable) == "boolean" then
                        usable = nativeUsable
                    else
                        usable = available[card:GetFullName()] == true
                    end
                end
                local effectiveRank, nextThreshold
                if (stage == "cards" or offerUsable) and type(id) == "number" and id >= 1 and id <= 10 then
                    effectiveRank, nextThreshold = card_rank_status(card, rank,
                        playerStatus.AlcoholCurrent, playerStatus.AlcoholMax, restriction)
                end
                if usable and (id == 1 or id == 2 or id == 4 or id == 5 or id == 9) then
                    local entry = playable[id] or {count = 0, rank = effectiveRank}
                    entry.count = entry.count + 1
                    playable[id] = entry
                end
                entries[#entries + 1] = '{"slot":' .. json(index) .. ',"id":' .. json(id)
                    .. ',"name":' .. json(card.ItemName:ToString())
                    .. ',"rank_index":' .. json(type(rank) == "number" and rank or nil)
                    .. ',"effective_rank":' .. json(effectiveRank)
                    .. ',"next_rank_intoxication":' .. json(nextThreshold)
                    .. ',"required_intoxication":' .. json(card.RequiredAlcohol)
                    .. ',"percentage_requirement":' .. json(card.bRequiredAlcoholIsPercentage)
                    .. ',"sealed":' .. json(card.bIsSealed)
                    .. ',"requires_unopened_glass":' .. json(card.bRequiresUnopenedGlass)
                    .. ',"usable":' .. json(usable)
                    .. (offerUsable ~= nil and ',"offer_usable":' .. json(offerUsable) or "") .. '}'
            end
        end
    end
    return '[' .. table.concat(entries, ',') .. ']', playable
end

local effectsWithoutDrinkChanges = {
    BCS_SkillEffect_ActivateDirectorAbility_Fam = true,
    -- Cool Off changes the live status when it executes; its effect records can
    -- stay registered afterward, including when the player cancels the card.
    BP_SkillEffect_AddAlcoholToPlayer_C = true,
    BP_SkillEffect_AddAlcoholMax_C = true,
    BP_SkillEffect_AddDrawCardByAlcoh_C = true,
    BP_SkillEffect_AddDrawCard_C = true,
    BP_SkillEffect_SelectGlass_CheckGlassAlcohol_C = true,
    BP_SkillEffect_ChangeOtherCardRandom_C = true,
    BP_SkillEffect_SelectGlassTwice_C = true,
    BP_SkillEffect_ReduceAlcoholResultRandom_C = true,
    BP_SkillEffect_SelectGlassTwice_Fam_C = true,
    BP_SkillEffect_RemoveGlass_C = true,
    BP_SkillEffect_ClearCards_C = true,
    BP_SkillEffect_GiveDeltaAlcohol_C = true,
}

local offsetEffects = {
    BCS_DrinkResultEffect_AddAlcohol = true,
    BP_DrinkResultEffect_AddAlcohol_C = true,
}

local function read_drink_effects(status, isFemme)
    local adjustments, reverse, overkill, redirect = {}, false, false, false
    local effects = status.DrinkResultEffects
    for index = 1, #effects do
        local effect = effects[index]
        if valid(effect) then
            local owner = effect.OwnerSkillItem
            if valid(owner) and owner.bIsFaceDown == true then return nil end
            local class = effect:GetClass():GetFName():ToString()
            if offsetEffects[class] and type(effect.Value) == "number" then
                adjustments[#adjustments + 1] = '{"kind":"add","value":' .. json(effect.Value) .. '}'
            elseif class == "BP_DrinkResultEffect_MultiplyAlco_C" and type(effect.Multiplier) == "number" then
                adjustments[#adjustments + 1] = '{"kind":"multiply","value":' .. json(effect.Multiplier) .. '}'
            elseif class == "BCS_DrinkResultEffect_InvertAlcohol" then
                adjustments[#adjustments + 1] = '{"kind":"invert"}'
                if isFemme then reverse = not reverse end
            elseif class == "BCS_DrinkResultEffect_OverkillOnly" and isFemme then
                overkill = true
            elseif class == "BCS_DrinkResultEffect_GiveDeltaAlcohol" and not isFemme then
                adjustments[#adjustments + 1] = '{"kind":"redirect"}'
                redirect = true
            else
                return nil
            end
        end
    end
    return '[' .. table.concat(adjustments, ',') .. ']', reverse, overkill, redirect
end

local function running_skills(subsystem)
    local skills, doping, doubleDrink = {}, false, false
    local effects = subsystem.RunningSkillEffects
    for index = #effects, 1, -1 do
        local effect = effects[index]
        if valid(effect) then
            local class = effect:GetClass():GetFName():ToString()
            skills[#skills + 1] = {class = class, effect = effect}
            doping = doping or class == "BP_SkillEffect_AddDrawCardByAlcoh_C"
            doubleDrink = doubleDrink or class == "BP_SkillEffect_SelectGlassTwice_C"
        end
    end
    return skills, doping, doubleDrink
end

local function cup_effects_can_be_compared(subsystem, playerStatus, femmeStatus, skills, aimedEffect)
    local ruleCovered, lastCall, blessing = standard_cup_rules(subsystem)
    if not ruleCovered or subsystem.bIsReverseGlassSelect then
        return false, nil, nil, nil, nil, nil, nil, ruleCovered and "reverse_order" or "rule"
    end
    local playerEffects, _, _, redirect = read_drink_effects(playerStatus, false)
    local femmeEffects, reverseFemme, overkillEffect = read_drink_effects(femmeStatus, true)
    if not playerEffects or not femmeEffects or (redirect and reverseFemme) then
        local blocked = not playerEffects and "player_drink_effect" or (not femmeEffects and "femme_drink_effect")
            or "redirect_with_reverse"
        return false, nil, nil, nil, nil, nil, nil, blocked
    end
    for _, skill in ipairs(skills) do
        if not effectsWithoutDrinkChanges[skill.class] and skill.class ~= aimedEffect then
            return false, nil, nil, nil, nil, nil, nil, "card_effect"
        end
    end
    local margin
    if lastCall or overkillEffect then
        local settings = subsystem.MainGameRule
        margin = valid(settings) and settings.OverkillAlcoholMargin or 10
    end
    return true, reverseFemme, margin, blessing and 10 or nil, playerEffects, femmeEffects, redirect
end

local function asta_base(subsystem, femmeStatus)
    if not valid(femmeStatus) then return nil end
    local asta, hasMultiplier = false, false
    local function check(rule)
        if not valid(rule) then return end
        local id = rule.SkillItemID
        local name = rule.ItemName:ToString():lower()
        asta = asta or astaNames[name] == true
        hasMultiplier = hasMultiplier or id == 1 or id == 2
            or name == "双倍" or name == "三倍" or name == "double" or name == "triple"
    end
    check(subsystem.CurrentFamSkill)
    local rules = subsystem.CurrentFamSkills
    for index = 1, #rules do check(rules[index]) end
    local amount = femmeStatus.AlcoholCurrent
    if asta and not hasMultiplier and type(amount) == "number" and amount >= 0 then
        return math.min(amount, 99)
    end
end

local function public_strength(drink, publicAsta)
    if not drink.bAlcoholFollowsBartender then return drink.Alcohol end
    -- The unmodified asset uses 1; unexpected overrides need an independently confirmed value.
    if drink.DrinkID == 120 and (drink.AppliedBlessingCount or 0) == 0
        and (drink.Alcohol == 1 or drink.Alcohol == publicAsta) then
        return publicAsta
    end
end

local function public_offer(boardAbility, publicAsta)
    local board = valid(boardAbility) and boardAbility["Drink Board"] or nil
    if not valid(board) then board = FindFirstOf("BP_DrinkBoard_C") end
    local offers, descriptions = {}, {}
    local unresolvedDynamic = false
    if valid(board) then
        local drinks = board["Drink Options"]
        for index = 1, #drinks do
            local drink = drinks[index]
            if valid(drink) then
                local dynamic = drink.bAlcoholFollowsBartender == true
                local abv = public_strength(drink, publicAsta)
                unresolvedDynamic = unresolvedDynamic or (dynamic and abv == nil)
                if abv then offers[#offers + 1] = abv end
                local reward = drink.AdditionalSpecialSkill
                descriptions[#descriptions + 1] = '{"name":' .. json(drink.DrinkName:ToString())
                    .. ',"id":' .. json(drink.DrinkID)
                    .. ',"reward_card_id":' .. json(valid(reward) and reward.SkillItemID or nil)
                    .. ',"abv":' .. json(abv) .. ',"dynamic":' .. json(dynamic) .. '}'
            end
        end
    end
    -- Preserve the public multiset without publishing any order from the board.
    table.sort(offers)
    table.sort(descriptions)
    return #offers == 3 and offers or nil, descriptions, unresolvedDynamic
end

local glassMethods = {"GetGlassLeft", "GetGlassCenter", "GetGlassRight"}
local targetingEffects = {
    BP_SkillEffect_SelectGlass_CheckGlassAlcohol_C = 1,
    BP_SkillEffect_SelectGlass_MultiplyAlcohol_C = 4,
    BP_SkillEffect_SelectGlassTwice_Fam_C = 5,
    BP_SkillEffect_RemoveGlass_C = 6,
    BP_SkillEffect_SelectGlass_ChangeDrink_CoinFlip_C = 8,
}
local targetingAbilities = {
    [1] = "GA_SkillEffect_SelectGlass_CheckGlassAlcohol_C",
    [4] = "GA_SkillEffect_SelectGlass_MultiplyAlcohol_C",
    [6] = "GA_SkillEffect_SelectGlass_RemoveGlass_C",
    [8] = "GA_SkillEffect_SelectGlass_ChangeDrinkByCoinflip_C",
}
local targetProperties = {[4] = "As BP Glass", [8] = "Selected Glass"}
local targetCards = {[1] = true, [2] = true, [4] = true, [5] = true, [6] = true, [8] = true}
local activeTurn, activeDirector, publicOffer, publicDrinks, publicAsta, unresolvedDynamic
local changes, seenGlasses, seenDrinkIds, pendingChange
local hadPickInput = false
local hadTrickInput = false
local hadCardInput = false
local roundCardsWidget
local drinksCommitted = false
local awaitingBartender = false
local pairInProgress = false
local firstPairSlot
local pairReductionChance
local bellInProgress, bellChance = false, nil
local bellSuccessByRank = {[0] = 50, 70, 90, 100}
local pairReductionByRank = {[0] = 0, 10, 25, 50}
local checkExtraByRank = {[0] = 0, 30, 60, 90}
local lastPlayable
local playedMatch = false
local lastMatch
local discardWatch, lastDiscard

local function reset_glass_changes()
    changes, seenGlasses, seenDrinkIds, pendingChange = {}, {}, {}, nil
end

local function was_selecting_pair(game, turn)
    local stream = io.open(pairPath, "r")
    if not stream then return false end
    local match, recordedTurn, picked = stream:read("*l", "*l", "*l")
    stream:close()
    if match ~= game or tonumber(recordedTurn) ~= turn then return false end
    local slot = tonumber(picked)
    return true, slot and slot >= 1 and slot <= #glassMethods and slot or nil
end

local function remember_pair(game, turn, picked)
    local stream = io.open(pairPath, "w")
    if not stream then return end
    stream:write(game, "\n", tostring(turn), "\n", picked and tostring(picked) or "", "\n")
    stream:close()
end

local function observe_pair_selection(trick, game, turn)
    if not pairInProgress or (not firstPairSlot and #trick.selected == 1) then
        pairInProgress, firstPairSlot = true, trick.selected[1]
        remember_pair(game, turn, firstPairSlot)
    end
    -- Once the first cup is chosen, its actor can lose its selection marker.
    -- A different marked cup is then the second choice, even if it is the only mark.
    if firstPairSlot and #trick.selected < 2 and trick.selected[1] ~= firstPairSlot then
        table.insert(trick.selected, 1, firstPairSlot)
        for position, slot in ipairs(trick.targetable) do
            if slot == firstPairSlot then
                table.remove(trick.targetable, position)
                break
            end
        end
    end
end

local function discards_and_wallet(subsystem, progress, widget)
    local coins = progress.CurrentCoins
    local cards = progress.CurrentSkillItems
    local settings = subsystem.MainGameRule
    local base = valid(settings) and settings.HandDiscardCoinPerCard or nil
    local cap = valid(settings) and settings.MaxCoins or coinCap
    if type(cap) ~= "number" or cap <= 0 then cap = coinCap end
    local multiplier = subsystem.CoinGainedMultiplier
    local discard, required, selected, adjusted = "null", nil, nil, nil
    if widget then
        discard, required, selected = discard_json(widget, cards)
        if type(required) == "number" and required > 0 and type(base) == "number" and type(coins) == "number" then
            adjusted = query(subsystem, "ApplyCoinGainedMultiplier", required * base)
            discardWatch = {
                hand = #cards, coins = coins, required = required, selected = selected,
                base = base, cap = cap, timeout = os.time() + 4,
                adjusted = adjusted,
            }
        end
    elseif discardWatch then
        local previous = discardWatch
        if os.time() > previous.timeout then
            discardWatch = nil
        elseif (previous.selected == previous.required or previous.selected == nil)
            and #cards <= previous.hand - previous.required and type(coins) == "number" then
            local raw = previous.required * previous.base
            local room = type(previous.cap) == "number" and math.max(0, previous.cap - previous.coins) or math.huge
            local actual = coins - previous.coins
            if actual == math.min(raw, room)
                or (type(previous.adjusted) == "number" and actual == math.min(previous.adjusted, room)) then
                lastDiscard = '{"count":' .. json(previous.required) .. ',"coins":' .. json(actual)
                    .. ',"before":' .. json(previous.coins) .. ',"after":' .. json(coins) .. '}'
                discardWatch = nil
            end
        end
    end
    local wallet = '{"coins":' .. json(coins) .. ',"discard_per_card":' .. json(base)
        .. ',"coin_cap":' .. json(cap) .. ',"gain_multiplier":' .. json(multiplier)
        .. ',"discard_reward_count":' .. json(required) .. ',"discard_reward_adjusted":' .. json(adjusted)
        .. ',"trick_cost":' .. json(query(subsystem, "GetTrickUseCoinCost"))
        .. ',"last_discard":' .. (lastDiscard or 'null') .. '}'
    return discard, wallet
end

local function current_trick(subsystem, cups, selecting, skills, selectingPair, selectingBell, aimingCard,
    cardInput, coinflip, pairHandoff, requireCollision)
    local item = subsystem.TrickCancelSkillItem
    local hasItem = valid(item)
    local cardId
    if coinflip then
        cardId = 8
    elseif selectingPair then
        cardId = 2
    elseif selectingBell then
        cardId = 5
    elseif aimingCard then
        cardId = aimingCard
    elseif cardInput and not selecting and hasItem and targetCards[item.SkillItemID] then
        cardId = item.SkillItemID
    end
    if not cardId then return nil end

    local targetable, available, selected, opened = {}, {}, {}, {}
    local bartender = subsystem.Bartender
    for index = 1, #glassMethods do
        local cup = cups[index]
        if valid(cup) then
            local isOpened = cup.bIsOpenedToPlayer == true
            local owner = (selectingPair or subsystem.bIsReverseGlassSelect == true) and cup.SelectedBy
            local claimed = valid(owner)
            local bartenderPicked = claimed and valid(bartender) and owner:GetAddress() == bartender:GetAddress()
            -- A bartender's pick does not confirm the player's card target.
            if not bartenderPicked and (cup.IsSelected == true or (selectingPair and claimed)) then
                selected[#selected + 1] = index
            elseif (not bartenderPicked or (not selectingPair and not selectingBell)) and (cardId ~= 1 or not isOpened) then
                local waiting = cup.WaitSelectForSkill == true
                if waiting or selecting then
                    local collision = query(cup, "GetActorEnableCollision")
                    if pairHandoff then
                        if waiting and collision == true then available[#available + 1] = index end
                    elseif collision == true or (not requireCollision and collision ~= false) then
                        if waiting then targetable[#targetable + 1] = index end
                        if selecting then available[#available + 1] = index end
                    end
                end
            end
            if isOpened then opened[#opened + 1] = index end
        end
    end
    if selectingPair or selectingBell then targetable = available end
    local successPercent, multiplier, checkExtra
    if cardId == 1 or cardId == 5 or cardId == 4 then
        for _, skill in ipairs(skills) do
            local id = targetingEffects[skill.class]
            if id == cardId then
                if id == 5 and type(skill.effect.RandomPercent) == "number" then
                    successPercent = skill.effect.RandomPercent
                end
                if id == 4 and type(skill.effect.Multiply) == "number" then
                    multiplier = skill.effect.Multiply
                end
                if id == 1 and type(skill.effect.RandomAdditionlalChance) == "number" then
                    checkExtra = skill.effect.RandomAdditionlalChance
                end
                break
            end
        end
    end
    return {
        id = cardId,
        name = hasItem and item.SkillItemID == cardId and not item.bIsFaceDown and item.ItemName:ToString() or nil,
        targetable = targetable, selected = selected, opened = opened, coinflip = coinflip, success = successPercent,
        multiplier = multiplier, checkExtra = checkExtra,
    }
end

local function trick_json(trick)
    if not trick then return "null" end
    return '{"id":' .. json(trick.id) .. ',"name":' .. json(trick.name)
        .. ',"targetable":[' .. table.concat(trick.targetable, ',') .. ']'
        .. ',"selected":[' .. table.concat(trick.selected, ',') .. ']'
        .. ',"opened":[' .. table.concat(trick.opened, ',') .. ']'
        .. ',"success_percent":' .. json(trick.success)
        .. ',"check_extra_percent":' .. json(trick.checkExtra)
        .. ',"pair_reduction_percent":' .. json(trick.pairReduction)
        .. ',"multiplier":' .. json(trick.multiplier)
        .. ',"followup_blessings":' .. json(trick.followupBlessings)
        .. ',"followup_bell_rank":' .. json(trick.followupBellRank)
        .. ',"followup_kiss":' .. json(trick.followupKiss)
        .. ',"coinflip":' .. json(trick.coinflip) .. '}'
end

local function alters_drink(id)
    return id == 4 or id == 8
end

local function record_glass_result(slot, before, after, cardId, drinkId, multiplier, priorDrinkId)
    changes[#changes + 1] = {slot = slot, before = before, after = after, cardId = cardId,
        drinkId = drinkId, multiplier = multiplier, priorDrinkId = priorDrinkId}
end

local function observe_glasses(trick, firstTrick, revealed, revealedIds, showingResult)
    if trick and alters_drink(trick.id) then
        if not pendingChange then
            if trick.coinflip then
                -- A connection made at the coin prompt can already see earlier checks.
                for index, abv in pairs(revealed) do
                    if seenGlasses[index] == nil then
                        seenGlasses[index], seenDrinkIds[index] = abv, revealedIds[index]
                    end
                end
            end
            pendingChange = {before = seenGlasses, beforeIds = seenDrinkIds, cardId = trick.id}
        end
        pendingChange.multiplier = trick.multiplier or pendingChange.multiplier
        pendingChange.target = trick.changeTarget or (#trick.selected == 1 and trick.selected[1])
            or pendingChange.target
        pendingChange.confirmed = pendingChange.confirmed or pendingChange.target ~= nil or trick.coinflip
        return
    end

    if pendingChange then
        local before = pendingChange.before
        local target = pendingChange.target
        if not target then
            local candidates = {}
            for index, abv in pairs(revealed) do
                if abv ~= before[index] then candidates[#candidates + 1] = index end
            end
            target = #candidates == 1 and candidates[1] or nil
        end
        if showingResult and pendingChange.confirmed and (not target or revealed[target] == nil
            or (revealed[target] == before[target] and revealedIds[target] == pendingChange.beforeIds[target])) then
            return
        end
        if target and revealed[target] ~= nil then
            record_glass_result(target, before[target], revealed[target], pendingChange.cardId, revealedIds[target],
                pendingChange.multiplier, pendingChange.beforeIds[target])
        elseif target and pendingChange.multiplier then
            record_glass_result(target, before[target], nil, pendingChange.cardId, nil, pendingChange.multiplier,
                pendingChange.beforeIds[target])
        elseif pendingChange.confirmed then
            return
        end
        pendingChange = nil
    elseif (alters_drink(firstTrick) or #changes > 0) and publicOffer then
        if firstTrick == 8 and #changes == 0 then
            -- The coin result opens its target. If it was the first card and only one
            -- glass has been opened, this also works when attaching after resolution.
            local slot, strength = next(revealed)
            if slot and not next(revealed, slot) and (strength == -3 or strength == 9) then
                record_glass_result(slot, nil, strength, 8, revealedIds[slot])
            end
        end
        -- A reader attached after a card resolves can still use any publicly
        -- revealed strength that did not exist in the starting wine group.
        local inOffer = {}
        for _, abv in ipairs(publicOffer) do inOffer[abv] = true end
        local edited = {}
        for _, change in ipairs(changes) do edited[change.slot] = change.after end
        for index, abv in pairs(revealed) do
            local before = seenGlasses[index]
            if edited[index] ~= abv and ((before ~= nil and before ~= abv) or not inOffer[abv]) then
                record_glass_result(index, seenGlasses[index], abv)
            end
        end
    end
    local current = {}
    for index, abv in pairs(seenGlasses) do current[index] = abv end
    for index, abv in pairs(revealed) do current[index] = abv end
    seenGlasses = current
    local currentIds = {}
    for index, id in pairs(seenDrinkIds) do currentIds[index] = id end
    for index, id in pairs(revealedIds) do currentIds[index] = id end
    seenDrinkIds = currentIds
end

local function glass_changes_json()
    local list = {}
    for _, change in ipairs(changes) do
        list[#list + 1] = '{"slot":' .. json(change.slot) .. ',"before":' .. json(change.before)
            .. ',"after":' .. json(change.after) .. ',"multiplier":' .. json(change.multiplier)
            .. ',"card_id":' .. json(change.cardId) .. ',"drink_id":' .. json(change.drinkId)
            .. ',"before_drink_id":' .. json(change.priorDrinkId) .. '}'
    end
    return '[' .. table.concat(list, ',') .. ']'
end

local subsystem, progress, selection
local glassGuides = {}
local guideScanDelay = 0

local function shown_glass_guide(guide)
    if not valid(guide) or guide.bIsShown ~= true or query(guide, "IsVisible") ~= true then return false end
    local tree = query(guide, "GetOuter")
    return visible(query(tree, "GetOuter"))
end

local function glass_guide_open()
    if guideScanDelay > 0 then
        guideScanDelay = guideScanDelay - 1
    else
        glassGuides = FindAllOf("WB_MainGame_SelectGlassGuide_C") or {}
        guideScanDelay = 2
    end
    for _, guide in ipairs(glassGuides) do
        if shown_glass_guide(guide) then return true end
    end
    return false
end

local function selection_for(director)
    if valid(selection) then return selection end
    local level = director:GetOuter()
    local world = valid(level) and level:GetOuter()
    if not valid(world) then return nil end
    local address = world:GetAddress()
    -- The game's selector belongs to a world. During travel other worlds can
    -- still have a live selector with a different input lock.
    for _, candidate in ipairs(FindAllOf("BCS_ActorSelectionSubsystem") or {}) do
        if valid(candidate) then
            local owner = candidate:GetOuter()
            if valid(owner) and owner:GetAddress() == address then
                selection = candidate
                return selection
            end
        end
    end
end

local function poll(problem)
    if problem ~= nil then
        local detail = tostring(problem):match("reader%.lua:%d+:[^\r\n]*")
        if detail then detail = detail:sub(1, 300):gsub("[\128-\255]", "?") end
        publish('"stage":"reader_error","match":' .. json(lastMatch) .. ',"turn":' .. json(activeTurn)
            .. ',"reader_error":' .. json(detail))
        return
    end
    if not valid(subsystem) then subsystem = FindFirstOf("BCS_MainGameSubsystem") end
    if not valid(progress) then progress = FindFirstOf("BCS_PlayerProgressSubsystem") end
    if not valid(subsystem) or subsystem.bIsGamePhase ~= true then
        if activeDirector then
            activeDirector = nil
            activeAbilities = {}
            selection, glassGuides = nil, {}
        end
        local stage = playedMatch and "between_matches" or "waiting"
        local coins = valid(progress) and progress.CurrentCoins or nil
        publish('"stage":' .. json(stage) .. ',"match":' .. json(lastMatch) .. ',"wallet":{"coins":' .. json(coins)
            .. ',"coin_cap":' .. json(coinCap) .. '}')
        return
    end
    playedMatch = true
    local director = subsystem.MainGameDirector
    local player = subsystem.Player
    local femme = subsystem.Bartender
    if not valid(director) or not valid(player) or not valid(femme) or not valid(progress) then
        publish('"stage":"waiting"')
        return
    end

    local cardsWidget = director.HandCardsWidget
    local playerStatus, femmeStatus = player.DrinkerStatus, femme.DrinkerStatus
    local turn = subsystem.CurrentTurn
    local game = director:GetFullName()
    lastMatch = game
    local directorAddress = director:GetAddress()
    if game ~= activeDirector then
        discardWatch, lastDiscard = nil, nil
        extraDiscardWidget, handScanDelay = nil, 0
        activeAbilities = {}
        selection, glassGuides = nil, {}
        guideScanDelay = 0
    end
    if turn ~= activeTurn or game ~= activeDirector then
        activeTurn, activeDirector, publicOffer, publicDrinks = turn, game, nil, nil
        publicAsta, unresolvedDynamic = nil, false
        hadPickInput, hadTrickInput, hadCardInput = false, false, false
        roundCardsWidget, extraHandWidget = nil, nil
        handScanDelay = 0
        drinksCommitted, awaitingBartender = false, false
        lastPlayable = nil
        bellInProgress, bellChance = false, nil
        pairInProgress, firstPairSlot = was_selecting_pair(game, turn)
        pairReductionChance = nil
        reset_glass_changes()
    end
    local proposedRule = rule_choice(active_ability("GA_MainGameState_SuggestChangeRules_C", directorAddress),
        progress, subsystem)
    local firstTrick = subsystem.FirstUsedTrickSkillItemID
    local usedCard = type(firstTrick) == "number" and firstTrick > 0
    local discardWidget = not proposedRule and discard_widget(cardsWidget) or nil
    local skills, doping, doubleDrink = running_skills(subsystem)
    local boardAbility, offerChoice
    local boardActive = false
    local trick, resolvingTrick, cardWait, cardWaitInput
    local glasses = {}
    local stage = "waiting"
    if proposedRule then
        stage = "rule"
    elseif discardWidget then
        stage = "discard"
    else
        boardAbility = active_ability("GA_MainGameState_PlayDrinkToBoard_C", directorAddress)
        offerChoice = boardAbility and boardAbility["WB Choise"] or nil
        boardActive = boardAbility ~= nil
        if boardActive and visible(offerChoice) then
            stage = "offer"
            hadPickInput, hadTrickInput, hadCardInput = false, false, false
            roundCardsWidget = nil
            drinksCommitted, awaitingBartender = false, false
            bellInProgress, bellChance = false, nil
            pairReductionChance = nil
            if pairInProgress then
                pairInProgress, firstPairSlot = false, nil
                os.remove(pairPath)
            end
            publicAsta = asta_base(subsystem, femmeStatus)
            publicOffer, publicDrinks, unresolvedDynamic = public_offer(boardAbility, publicAsta)
            reset_glass_changes()
        else
            local selectAbility = active_ability("GA_MainGameState_SelectGlassPlayer_C", directorAddress)
            local cardAbility = active_ability("GA_MainGameState_SelectTrickCard_C", directorAddress)
            local cardInput = cardAbility ~= nil
            hadCardInput = hadCardInput or cardInput
            local afterCard = hadCardInput or hadTrickInput or usedCard
            if cardAbility and valid(cardAbility["WB Cards"]) then
                roundCardsWidget = cardAbility["WB Cards"]
            end
            local pairAbility = (doubleDrink or pairInProgress or firstTrick == 2)
                and active_ability("GA_SkillEffect_SelectGlassTwice_C", directorAddress) or nil
            local handler = subsystem.GlassPlacementHandler
            local onBoard = valid(handler) and #handler.GlassesOnBoard > 0
            local selecting = (selectAbility or pairAbility) and onBoard
            local hasMarkedTarget = false
            if onBoard then
                for index, method in ipairs(glassMethods) do
                    local glass = query(handler, method)
                    glasses[index] = glass
                    hasMarkedTarget = hasMarkedTarget or (valid(glass) and glass.WaitSelectForSkill == true) or false
                end
            end
            local aimingCard, aimingAbility
            local overlappingTargets = false
            -- The ordinary picker can be active while the card still owns cup input.
            if not pairAbility then
                local item = subsystem.TrickCancelSkillItem
                if valid(item) and targetingAbilities[item.SkillItemID] then
                    aimingCard = item.SkillItemID
                    aimingAbility = active_ability(targetingAbilities[aimingCard], directorAddress)
                end
                if not aimingAbility then
                    for _, skill in ipairs(skills) do
                        local id = targetingEffects[skill.class]
                        if id and targetingAbilities[id] then
                            aimingAbility = active_ability(targetingAbilities[id], directorAddress)
                            if aimingAbility then
                                aimingCard = id
                                break
                            end
                        end
                    end
                end
                -- The cancel item and effect list can clear during a follow-up
                -- card even though FirstUsedTrickSkillItemID still names the first card.
                if not aimingAbility and onBoard and hasMarkedTarget and afterCard then
                    for id, class in pairs(targetingAbilities) do
                        local candidate = active_ability(class, directorAddress)
                        local property = targetProperties[id]
                        if candidate and not (property and valid(candidate[property])) then
                            if aimingAbility then
                                aimingAbility, aimingCard, overlappingTargets = nil, nil, true
                                break
                            end
                            aimingAbility, aimingCard = candidate, id
                        end
                    end
                elseif not aimingAbility and onBoard and targetingAbilities[firstTrick] then
                    aimingAbility = active_ability(targetingAbilities[firstTrick], directorAddress)
                    if aimingAbility then aimingCard = firstTrick end
                end
            end
            local coinflip = subsystem.bIsRecoverCoinFlip ~= true and visible(FindFirstOf("WB_CoinFlip_C"))
            local bartenderPicking = false
            if not drinksCommitted and (hadTrickInput or hadPickInput or not (cardInput or selecting or aimingAbility)) then
                drinksCommitted = active_ability("GA_MainGameState_SelectedGlassBoth_C", directorAddress) ~= nil
                    or active_ability("GA_MainGameState_Cheer_C", directorAddress) ~= nil
                if not drinksCommitted and subsystem.bIsReverseGlassSelect ~= true then
                    bartenderPicking = active_ability("GA_MainGameState_SelectGlassBartender_C", directorAddress) ~= nil
                    awaitingBartender = awaitingBartender or bartenderPicking
                end
            end
            if drinksCommitted then
                stage = "settling"
                hadTrickInput = false
            elseif (afterCard or hadPickInput) and not awaitingBartender
                and query(subsystem, "IsTrickOveruseSelfDestructPending") == true then
                stage = "trick_overuse"
            elseif afterCard or selecting or aimingAbility or coinflip or publicDrinks then
                local inDialogue = afterCard and query(subsystem, "IsDialogueVisible") == true
                local pairEvidence = (pairInProgress and firstPairSlot ~= nil) or doubleDrink or firstTrick == 2
                local selectionEnabled
                if selecting or aimingAbility or cardInput or pairEvidence or (afterCard and onBoard) then
                    selectionEnabled = query(selection_for(director), "IsSelectionEnabled")
                end
                -- A visible drinking prompt plus cup collision can establish input when
                -- the selector is missing. An explicit lock always wins.
                local guideOpen = (not selecting or selectionEnabled == nil) and not coinflip and not bartenderPicking
                    and not boardActive and not inDialogue and onBoard and afterCard and glass_guide_open()
                selecting = selecting or guideOpen
                -- The native picker enables the selector independently of subtitles.
                local canClickGlass = selectionEnabled == true
                    and (not inDialogue or selectAbility ~= nil or pairAbility ~= nil or aimingAbility ~= nil)
                local guideFallback = guideOpen and selectionEnabled == nil and not aimingAbility
                local requireCollision = inDialogue or guideOpen
                local clickableCups = 0
                if selecting and (canClickGlass or guideFallback) then
                    for index = 1, #glassMethods do
                        local glass = glasses[index]
                        if valid(glass) and glass.IsSelected ~= true then
                            local collision = query(glass, "GetActorEnableCollision")
                            if collision == true or (not requireCollision and collision ~= false) then
                                clickableCups = clickableCups + 1
                            end
                        end
                    end
                end
                local pickOpen = clickableCups > 0 and not overlappingTargets
                local availableHand
                if not pickOpen and not bartenderPicking and not inDialogue and (afterCard or publicDrinks) then
                    -- A previously captured widget can remain visible while the director opens a different hand.
                    availableHand = open_hand(roundCardsWidget, cardInput)
                        or open_hand(cardsWidget, cardInput)
                        or (afterCard and open_hand(extraHandWidget, false))
                end
                -- Between activations, native markers can establish the first choice
                -- when the bridge missed the frame where it happened.
                local pairHandoff = not selecting and not availableHand and not bartenderPicking and not boardActive
                    and not coinflip and not aimingAbility and onBoard and pairEvidence
                local pairSelection = pairAbility ~= nil or pairHandoff or (selecting and pairEvidence and not aimingAbility)
                local bellSelection = selecting and not aimingAbility and (bellInProgress or firstTrick == 5)
                trick = current_trick(subsystem, glasses, selecting, skills, pairSelection, bellSelection,
                    aimingAbility and aimingCard, cardInput, coinflip, pairHandoff, requireCollision)
                if pairHandoff and not firstPairSlot
                    and (not canClickGlass or #trick.selected ~= 1 or #trick.targetable == 0) then
                    trick = nil
                end
                local trickOpen, pairComplete = false, false
                if trick then
                    local property = targetProperties[trick.id]
                    if property then
                        local ability = (aimingCard == trick.id and aimingAbility)
                            or active_ability(targetingAbilities[trick.id], directorAddress)
                        local target = ability and ability[property]
                        if valid(target) then
                            for index = 1, #glassMethods do
                                if valid(glasses[index]) and glasses[index]:GetAddress() == target:GetAddress() then
                                    trick.changeTarget = index
                                    break
                                end
                            end
                        end
                    end
                    if trick.id == 2 and (selecting or pairHandoff) then observe_pair_selection(trick, game, turn) end
                    pairComplete = trick.id == 2 and #trick.selected >= 2
                    local confirmed = pairComplete
                        or (trick.id ~= 2 and (#trick.selected > 0 or trick.changeTarget ~= nil))
                        or (trick.id == 8 and pendingChange and pendingChange.confirmed)
                    trickOpen = trick.coinflip
                        or ((canClickGlass or guideFallback) and not confirmed and #trick.targetable > 0)
                end
                if pairComplete then
                    stage, resolvingTrick, trick = "card_result", trick, nil
                    drinksCommitted, hadTrickInput = true, false
                elseif availableHand and not (trickOpen and (aimingAbility or trick.coinflip)) then
                    cardsWidget = availableHand
                    resolvingTrick, trick = trick, nil
                    stage = "cards"
                    hadTrickInput, awaitingBartender = false, false
                    bellInProgress, bellChance = false, nil
                    if pairInProgress and not doubleDrink then
                        pairInProgress, firstPairSlot = false, nil
                        pairReductionChance = nil
                        os.remove(pairPath)
                    end
                elseif trickOpen then
                    stage = "trick"
                    hadTrickInput, awaitingBartender = true, false
                elseif pickOpen and not (pairSelection or bellSelection) then
                    resolvingTrick, trick = trick, nil
                    stage = "pick"
                    hadPickInput, hadTrickInput, awaitingBartender = true, false, false
                elseif trick then
                    hadTrickInput = true
                    stage = awaitingBartender and "settling" or "card_result"
                    resolvingTrick, trick = trick, nil
                elseif awaitingBartender or hadPickInput then
                    stage = "settling"
                elseif hadTrickInput or usedCard then
                    stage = "card_result"
                end
                if stage == "card_result" then
                    if pairComplete then
                        cardWait = inDialogue and "pair_dialogue" or "pair_complete"
                    elseif overlappingTargets then
                        cardWait = "overlapping_targets"
                    elseif inDialogue then
                        cardWait = "dialogue"
                    elseif selecting or aimingAbility or pairHandoff then
                        if selectionEnabled == nil then
                            cardWait = "selector_unavailable"
                        else
                            cardWait = canClickGlass and "no_target" or "glass_locked"
                        end
                    else
                        cardWait = "no_open_input"
                    end
                    cardWaitInput = '{"first_card_id":' .. json(usedCard and firstTrick or nil)
                        .. ',"target_card_id":' .. json(resolvingTrick and resolvingTrick.id)
                        .. ',"selector_enabled":' .. json(selectionEnabled)
                        .. ',"cup_ability":' .. json(selectAbility ~= nil)
                        .. ',"pair_ability":' .. json(pairAbility ~= nil)
                        .. ',"target_ability":' .. json(aimingAbility ~= nil)
                        .. ',"hand_ability":' .. json(cardInput)
                        .. ',"dialogue_visible":' .. json(inDialogue)
                        .. ',"cup_guide":' .. json(guideOpen == true)
                        .. ',"clickable_cups":' .. json(clickableCups) .. '}'
                end
            elseif hadPickInput or awaitingBartender then
                stage = "settling"
            end
        end
    end

    local limit = query(progress, "GetHandLimit")
    if type(limit) ~= "number" then limit = progress.BaseHandLimit end
    local handCount = #progress.CurrentSkillItems
    local discard, wallet = discards_and_wallet(subsystem, progress, discardWidget)
    local playerAtLimit = valid(playerStatus) and playerStatus.AlcoholMax > 0
        and playerStatus.AlcoholCurrent >= playerStatus.AlcoholMax
    if stage ~= "discard" and ((playerAtLimit and (stage == "waiting" or stage == "settling"))
        or (valid(playerStatus) and playerStatus.bBusted == true)
        or (valid(femmeStatus) and femmeStatus.bBusted == true)) then
        stage = "settling"
    end
    if stage == "waiting" or stage == "settling" or stage == "trick_overuse" then
        if stage == "waiting" then
            if boardActive then
                stage = "preparing_offer"
            elseif query(subsystem, "IsDialogueVisible") == true then
                stage = "dialogue"
            end
        end
        local outcome = stage == "settling" and valid(playerStatus) and valid(femmeStatus)
            and ',"player":' .. status_json(playerStatus) .. ',"femme":' .. status_json(femmeStatus) or ""
        local settlementDialogue = stage == "settling" and query(subsystem, "IsDialogueVisible") == true
        publish('"stage":' .. json(stage) .. ',"match":' .. json(game) .. ',"turn":' .. json(turn) .. outcome
            .. (settlementDialogue and ',"settlement_dialogue":true' or "")
            .. ',"hand_count":' .. json(handCount) .. ',"hand_limit":' .. json(limit) .. ',"wallet":' .. wallet)
        return
    end

    if not valid(playerStatus) or not valid(femmeStatus) then
        publish('"stage":"waiting"')
        return
    end
    local restriction = subsystem.TrickUseRestriction
    local firstOnly = restriction and restriction.bLockToFirstUsedSkillItemID == true
    local hand, playable = hand_json(subsystem, progress, cardsWidget, stage, playerStatus, restriction)
    if stage == "cards" then lastPlayable = playable end
    if trick and trick.id == 1 then
        local prior = lastPlayable and lastPlayable[1]
        trick.checkExtra = trick.checkExtra or (prior and checkExtraByRank[prior.rank])
    elseif trick and trick.id == 2 then
        for _, skill in ipairs(skills) do
            if skill.class == "BP_SkillEffect_ReduceAlcoholResultRandom_C"
                and type(skill.effect.RandomPercent) == "number" then
                pairReductionChance = skill.effect.RandomPercent
                break
            end
        end
        local prior = lastPlayable and lastPlayable[2]
        pairReductionChance = pairReductionChance or (prior and pairReductionByRank[prior.rank])
        trick.pairReduction = pairReductionChance
    end
    if trick and trick.id == 5 then
        local priorBell = lastPlayable and lastPlayable[5]
        bellInProgress = true
        bellChance = trick.success or bellChance or (priorBell and bellSuccessByRank[priorBell.rank])
        trick.success = bellChance
    end
    if trick and trick.id == 4 and lastPlayable and lastPlayable[4] then
        trick.multiplier = trick.multiplier or (lastPlayable[4].rank and lastPlayable[4].rank + 2)
        trick.followupBlessings = lastPlayable[4].count - 1
        if not firstOnly then
            trick.followupBellRank = lastPlayable[5] and (lastPlayable[5].rank or 0)
            trick.followupKiss = lastPlayable[9] ~= nil
        end
    end
    local aimedEffect
    local card = trick or resolvingTrick
    if card and card.id == 4 then
        aimedEffect = "BP_SkillEffect_SelectGlass_MultiplyAlcohol_C"
    elseif card and card.id == 8 then
        aimedEffect = "BP_SkillEffect_SelectGlass_ChangeDrink_CoinFlip_C"
    end
    local standard, reverseFemme, overkillMargin, blessingDrop, playerEffects, femmeEffects, redirect, settlementBlock =
        cup_effects_can_be_compared(subsystem, playerStatus, femmeStatus, skills, aimedEffect)
    local trickSettlementKnown = trick ~= nil and standard
        and (trick.id == 2 or trick.id == 4 or trick.id == 5 or trick.id == 6)
    local readCups = stage == "cards" or stage == "pick" or stage == "trick" or stage == "card_result"

    local offers, known, revealed = nil, {"null", "null", "null"}, {}
    local knownDrinks, revealedIds = {"null", "null", "null"}, {}
    if stage == "offer" or readCups then
        if not publicDrinks then publicOffer, publicDrinks, unresolvedDynamic = public_offer(boardAbility, publicAsta) end
        offers = publicOffer
    end
    if readCups then
        for index = 1, #glassMethods do
            local cup = glasses[index]
            if valid(cup) then
                if cup.bIsOpenedToPlayer and cup.bIsKnownToPlayer then
                    local drink = cup.DrinkData
                    if valid(drink) then
                        local abv = public_strength(drink, publicAsta)
                        local effect = cup.EffectToDrink
                        local multiplier = effect and effect.Multiplier
                        if type(abv) == "number" and type(multiplier) == "number" and multiplier ~= 1 then
                            local amount = abv * multiplier
                            abv = math.max(-99, math.min(99, amount < 0 and math.ceil(amount) or math.floor(amount)))
                        end
                        known[index] = json(abv)
                        knownDrinks[index] = json(drink.DrinkID)
                        revealedIds[index] = drink.DrinkID
                        revealed[index] = abv
                    end
                end
            end
        end
        if pendingChange and resolvingTrick and resolvingTrick.id == pendingChange.cardId then
            observe_glasses(resolvingTrick, firstTrick, revealed, revealedIds, false)
        end
        observe_glasses(trick, firstTrick, revealed, revealedIds, stage == "card_result")
    end
    if readCups and (pairInProgress or doubleDrink or firstTrick == 2 or firstTrick == 5 or firstTrick == 6
        or (firstTrick == 9 and not redirect)) then
        standard = false
        settlementBlock = settlementBlock or "card_selection"
    end
    local refreshCost = stage == "offer" and boardAbility.RerollCost or nil
    local rerollCount = stage == "offer" and boardAbility.RerollCount or nil
    if stage == "offer" then
        if offerChoice.UseMoney == true and type(offerChoice.UseMoneyCount) == "number" then
            refreshCost = type(refreshCost) == "number" and math.max(refreshCost, offerChoice.UseMoneyCount)
                or offerChoice.UseMoneyCount
        end
    end
    local canChange = type(refreshCost) == "number" and refreshCost <= progress.CurrentCoins
        and query(offerChoice.NavButtonLeft, "GetIsEnabled") ~= false
    publish('"stage":' .. json(stage) .. ',"match":' .. json(game) .. ',"turn":' .. json(turn)
        .. ',"card_wait":' .. json(cardWait)
        .. ',"card_wait_input":' .. (cardWaitInput or 'null')
        .. ',"trick":' .. trick_json(trick)
        .. ',"player":' .. status_json(playerStatus) .. ',"femme":' .. status_json(femmeStatus)
        .. ',"standard_rules":' .. json(standard) .. ',"can_change":' .. json(canChange)
        .. ',"settlement_block":' .. json(settlementBlock)
        .. ',"trick_settlement_known":' .. json(trickSettlementKnown == true)
        .. ',"drink_refresh_cost":' .. json(type(refreshCost) == "number" and refreshCost or nil)
        .. ',"drink_refresh_count":' .. json(type(rerollCount) == "number" and rerollCount or nil)
        .. ',"femme_reverse":' .. json(reverseFemme == true)
        .. ',"femme_overkill_margin":' .. json(type(overkillMargin) == "number" and overkillMargin or nil)
        .. ',"player_blessing_drop":' .. json(blessingDrop)
        .. ',"player_drink_effects":' .. (playerEffects or '[]')
        .. ',"femme_drink_effects":' .. (femmeEffects or '[]')
        .. ',"doping_active":' .. json(doping)
        .. ',"trick_locked_to_first":' .. json(firstOnly == true)
        .. ',"reset_hand_used":' .. json(stage == "cards" and (firstTrick == 10
            or query(subsystem, "WasTrickUsedThisRound", 10) == true))
        .. ',"fixed_card_drinks":' .. json(standard and not reverseFemme and subsystem.CoinGainedMultiplier == 1)
        .. ',"rule":' .. (proposedRule or 'null')
        .. ',"offers":[' .. table.concat(offers or {}, ',') .. '],"known_cups":[' .. table.concat(known, ',') .. ']'
        .. ',"known_drinks":[' .. table.concat(knownDrinks, ',') .. ']'
        .. ',"glass_changes":' .. glass_changes_json() .. ',"unresolved_glass_change":'
        .. json((pendingChange and pendingChange.confirmed == true and not trick)
            or (not pendingChange and alters_drink(firstTrick) and #changes == 0))
        .. ',"public_drinks":[' .. table.concat(publicDrinks or {}, ',') .. ']'
        .. ',"unresolved_dynamic_drink":' .. json(unresolvedDynamic == true)
        .. ',"hand_count":' .. json(handCount)
        .. ',"hand_limit":' .. json(type(limit) == "number" and limit or nil)
        .. ',"discard":' .. discard .. ',"wallet":' .. wallet
        .. ',"hand":' .. hand)
end

return poll
