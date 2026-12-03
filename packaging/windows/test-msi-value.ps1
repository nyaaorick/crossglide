param([Parameter(Mandatory)][string]$Reader)
$ErrorActionPreference = 'Stop'

class FixtureRecord {
    [string] StringData([int]$field) {
        if ($field -ne 1) { throw "Unexpected field $field" }
        return 'Crossglide'
    }
}

class FixtureView {
    [int] Execute() { return 101 }
    [FixtureRecord] Fetch() { return [FixtureRecord]::new() }
    [int] Close() { return 202 }
}

class FixtureDatabase {
    [FixtureView] OpenView([string]$query) {
        if ($query -cne "SELECT Value FROM Property WHERE Property = 'ProductName'") {
            throw "Unexpected query $query"
        }
        return [FixtureView]::new()
    }
}

# The updater uses this short type name to release its COM objects. Resolve it
# to a fixture type in this process before loading the production function.
Add-Type @'
namespace Runtime.InteropServices {
    public static class Marshal {
        public static int FinalReleaseComObject(object value) { return 0; }
    }
}
'@

$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Reader, [ref]$null, [ref]$errors)
if ($errors) { throw ($errors -join [Environment]::NewLine) }
$readerFunction = $ast.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -eq 'Read-MsiValue'
}, $false)
if (!$readerFunction) { throw "Missing Read-MsiValue in $Reader" }
. ([scriptblock]::Create($readerFunction.Extent.Text))

$query = "SELECT Value FROM Property WHERE Property = 'ProductName'"
$items = @(Read-MsiValue ([FixtureDatabase]::new()) $query)
if ($items.Count -ne 1 -or $items[0] -isnot [string] -or $items[0] -cne 'Crossglide') {
    throw "Expected one ProductName string from $Reader, got $($items.Count) items [$($items -join ', ')]"
}
