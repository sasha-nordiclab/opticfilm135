// Decompile every function whose demangled name contains one of the given
// substrings and write the C text to one file per function.
//   analyzeHeadless DIR NAME -process ScanApi -noanalysis \
//     -scriptPath tools/ghidra -postScript DecompileByName.java OUTDIR SUBSTR...
import java.io.File;
import java.io.PrintWriter;

import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.listing.Function;

public class DecompileByName extends GhidraScript {
    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        File out = new File(args[0]);
        out.mkdirs();
        DecompInterface decomp = new DecompInterface();
        decomp.openProgram(currentProgram);
        int count = 0;
        for (Function f : currentProgram.getFunctionManager().getFunctions(true)) {
            String name = f.getName(true);
            boolean wanted = false;
            for (int i = 1; i < args.length; i++) {
                if (name.contains(args[i])) {
                    wanted = true;
                }
            }
            if (!wanted) {
                continue;
            }
            DecompileResults r = decomp.decompileFunction(f, 120, monitor);
            if (r.getDecompiledFunction() == null) {
                println("failed: " + name);
                continue;
            }
            String file = name.replaceAll("[^A-Za-z0-9_]+", "_") + "@" + f.getEntryPoint() + ".c";
            try (PrintWriter w = new PrintWriter(new File(out, file))) {
                w.println("// " + f.getPrototypeString(true, false));
                w.print(r.getDecompiledFunction().getC());
            }
            count++;
        }
        println("decompiled " + count + " functions to " + out);
    }
}
