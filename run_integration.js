// Auto-generated PixInsight Script
function integrate(files, outputPath) {
    var P = new ImageIntegration;
    P.images = files.map(f => [true, f, ""]);
    P.combination = ImageIntegration.prototype.Average;
    P.normalization = ImageIntegration.prototype.NoNormalization;
    P.rejection = ImageIntegration.prototype.WinsorizedSigmaClip;
    P.rejectionNormalization = ImageIntegration.prototype.NoNormalization;
    P.executeGlobal();
    var window = ImageWindow.activeWindow;
    window.saveAs(outputPath, false, false, true, false);
    window.forceClose();
}
