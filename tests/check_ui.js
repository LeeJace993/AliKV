// Run with Node.js against the two generated offline HTML files.
const fs = require("node:fs")
const vm = require("node:vm")
const assert = require("node:assert/strict")
for (const file of process.argv.slice(2)) {
    const elements = {}
    class Field {
        set id(id) { elements[id] = this }
        get valueAsNumber() { return Number(this.value) }
        append() {}
        click() {}
    }
    const document = {
        createElement: () => new Field(),
        getElementById: id => elements[id] ??= new Field(),
        addEventListener() {}
    }
    let saved
    class Blob { constructor([text]) { saved = JSON.parse(text) } }
    const source = fs.readFileSync(file, "utf8").split("<script>")[1].split("</script>")[0]
    const context = vm.createContext({document, Blob, URL: {createObjectURL() {}}, setTimeout() {}})
    vm.runInContext(source, context)
    const valid = () => vm.runInContext("validate()", context)
    assert.equal(valid(), true)
    const scenario = elements.member_count ? "nof-vsegment-4node" : "nof-2node"
    assert.equal(elements.disks_per_target.value, elements.member_count ? 11 : 7)
    elements.disks_per_target.value = 0
    assert.equal(valid(), false)
    elements.disks_per_target.value = 7
    elements.save.onclick()
    assert.equal(saved.scenarios[scenario].disks_per_target, 7)
    assert.deepEqual(saved.nof.disks.node3, [])
    elements.disks_per_target.value = 11
    assert.equal(valid(), true)
    const disks = Array.from({length: 11}, (_, i) => "0000:" + String(i).padStart(2,"0") + ":00.0")
    for (const id in elements) {
        if (id.startsWith("pci-")) elements[id].value = disks.join("\n")
    }
    assert.equal(valid(), true)
    if (elements.member_count) {
        assert.equal(elements.member_count.value, 4)
        elements.member_count.value = 45
        assert.equal(valid(), false)
        elements.member_count.value = 8
        elements["pci-node1"].value = disks.slice(1).join(" ")
        assert.equal(valid(), false)
        elements["pci-node1"].value = disks.join(",")
    }
    elements.save.onclick()
    assert.equal(saved.nof.disks.node3.length, 11)
    if (elements.member_count) assert.equal(saved.scenarios["nof-vsegment-4node"].member_count, 8)
    elements["pci-node3"].value = disks.concat(disks).join(",")
    assert.equal(valid(), false)
    console.log(file, "OK")
}
