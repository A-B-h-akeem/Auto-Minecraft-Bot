from agent.codegen.checks import static_problems


def problems(code, data):
    return static_problems(code, data)


def test_good_code_passes(data):
    assert problems("await mineBlock('oak_log', 3)\nawait craftItem('oak_planks', 4)\nlog('ok')", data) == []


def test_hallucinated_apis(data):
    p = problems("const x = bot.nearby_blocks.oak_log\nconst n = bot.inventory.oak_log\nlog(bot.position)", data)
    assert any("nearby_blocks" in s for s in p)
    assert any("bot.inventory.oak_log" in s for s in p)
    assert any("bot.entity.position" in s for s in p)


def test_bad_names_get_suggestions(data):
    p = problems("await craftItem('planks', 4)", data)
    assert any("'planks' is not a Minecraft item name" in s and "oak_planks" in s for s in p)


def test_object_count_and_forbidden(data):
    p = problems("await craftItem('stick', {planks: 1})\nsetTimeout(() => {}, 10)\nrequire('fs')", data)
    assert any("count is a number" in s for s in p)
    assert any("setTimeout" in s for s in p)
    assert any("require" in s for s in p)


def test_uncalled_and_unawaited_functions(data):
    assert any("never called" in s for s in problems("async function go() { await mineBlock('oak_log', 1) }", data))
    assert any("await go()" in s for s in problems("async function go() { await mineBlock('oak_log', 1) }\ngo()", data))
    assert problems("async function go() { await mineBlock('oak_log', 1) }\nawait go()", data) == []


def test_syntax_error_has_line(data):
    p = problems("log(1)\nconst x = ;", data)
    assert any("syntax error on line 2" in s for s in p)


def test_explore_directions(data):
    dig_for_logs = "const t = () => bot.findBlock({ matching: mcData.blocksByName.oak_log.id, maxDistance: 32 })\nawait exploreUntil('down', 50, t)"
    assert any("on the surface" in s for s in problems(dig_for_logs, data))
    assert any("direction must be" in s for s in problems("await exploreUntil('up', 50, () => null)", data))
    dig_for_iron = "const t = () => bot.findBlock({ matching: mcData.blocksByName.iron_ore.id, maxDistance: 32 })\nawait exploreUntil('down', 50, t)"
    assert problems(dig_for_iron, data) == []


def test_ores_need_digging(data):
    walk_for_iron = "const t = () => bot.findBlock({ matching: mcData.blocksByName.iron_ore.id, maxDistance: 32 })\nawait exploreUntil('north', 40, t)"
    assert any("ores are underground" in s for s in problems(walk_for_iron, data))


def test_smelted_items_are_not_crafted(data):
    assert any("use smeltItem('raw_iron'" in s for s in problems("await craftItem('iron_ingot', 3)", data))
