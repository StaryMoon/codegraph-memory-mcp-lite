class TinyRestorationModel:
    def __init__(self, channels: int = 3):
        self.channels = channels

    def forward(self, image):
        return image
