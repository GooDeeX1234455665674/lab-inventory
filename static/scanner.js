const scanner = document.querySelector("#scanner");
const camera = document.querySelector("#camera");
const startButton = document.querySelector("#start-camera");
const stopButton = document.querySelector("#stop-camera");
const photoInput = document.querySelector("#qr-photo");
const statusLine = document.querySelector("#scanner-status");
const canvas = document.createElement("canvas");
const context = canvas.getContext("2d", { willReadFrequently: true });
let stream = null;
let frame = null;
let lastRead = 0;

function scanImage(image, width, height, maxSide) {
    const scale = Math.min(1, maxSide / Math.max(width, height));
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    const pixels = context.getImageData(0, 0, canvas.width, canvas.height);
    return window.jsQR(pixels.data, pixels.width, pixels.height);
}

function followQr(qr) {
    if (!qr) {
        return false;
    }

    let path;
    try {
        path = new URL(qr.data).pathname;
    } catch {
        statusLine.textContent = "Это QR-код другого проекта. Наведите камеру на этикетку ящика.";
        return false;
    }

    const kit = path.match(/\/qr\/([A-Za-z0-9_-]{24})\/?$/);
    if (!kit) {
        statusLine.textContent = "Это QR-код другого проекта. Наведите камеру на этикетку ящика.";
        return false;
    }

    stopCamera();
    window.location.assign(scanner.dataset.qrRoot.replace("TOKEN", kit[1]));
    return true;
}

function readFrame(timestamp) {
    if (camera.readyState >= 2 && timestamp - lastRead > 160) {
        lastRead = timestamp;
        const result = scanImage(camera, camera.videoWidth, camera.videoHeight, 900);
        if (followQr(result)) {
            return;
        }
    }
    frame = window.requestAnimationFrame(readFrame);
}

function stopCamera() {
    window.cancelAnimationFrame(frame);
    if (stream) {
        stream.getTracks().forEach((track) => track.stop());
        stream = null;
    }
    camera.srcObject = null;
    camera.hidden = true;
    stopButton.hidden = true;
    startButton.hidden = !navigator.mediaDevices?.getUserMedia;
}

startButton.addEventListener("click", async () => {
    startButton.disabled = true;
    try {
        stream = await navigator.mediaDevices.getUserMedia({
            video: { facingMode: { ideal: "environment" } },
            audio: false,
        });
        camera.srcObject = stream;
        camera.hidden = false;
        await camera.play();
        startButton.hidden = true;
        stopButton.hidden = false;
        statusLine.textContent = "Поместите QR-код в кадр.";
        frame = window.requestAnimationFrame(readFrame);
    } catch {
        stopCamera();
        statusLine.textContent = "Разрешите доступ к камере или снимите QR по кнопке ниже.";
    } finally {
        startButton.disabled = false;
    }
});

stopButton.addEventListener("click", () => {
    stopCamera();
    statusLine.textContent = "Камера выключена.";
});

photoInput.addEventListener("change", () => {
    const file = photoInput.files[0];
    if (!file) {
        return;
    }
    stopCamera();
    const url = URL.createObjectURL(file);
    const photo = new Image();
    photo.onload = () => {
        try {
            const result = scanImage(photo, photo.naturalWidth, photo.naturalHeight, 1600);
            if (!result) {
                statusLine.textContent = "QR не распознан. Снимите этикетку ближе при хорошем освещении.";
            } else {
                followQr(result);
            }
        } finally {
            URL.revokeObjectURL(url);
            photoInput.value = "";
        }
    };
    photo.onerror = () => {
        URL.revokeObjectURL(url);
        photoInput.value = "";
        statusLine.textContent = "Не удалось открыть снимок. Попробуйте сделать его снова.";
    };
    photo.src = url;
});

window.addEventListener("pagehide", stopCamera);
if (navigator.mediaDevices?.getUserMedia) {
    startButton.hidden = false;
} else {
    statusLine.textContent = "На этом адресе можно отсканировать QR по снимку. Камера в реальном времени доступна по HTTPS.";
}
