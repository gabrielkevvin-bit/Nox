"""Small confirmation views for destructive private-memory actions."""
from __future__ import annotations
import discord


class ConfirmView(discord.ui.View):
    def __init__(self, user_id: int, confirm_label: str = "Ya, hapus"):
        super().__init__(timeout=30)
        self.user_id = user_id
        self.value: bool | None = None
        self.confirm.label = confirm_label

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.user_id:
            return True
        await interaction.response.send_message("Tombol ini bukan milikmu.", ephemeral=True)
        return False

    @discord.ui.button(label="Ya, hapus", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.value = True
        await interaction.response.edit_message(content="Memproses…", view=None)
        self.stop()

    @discord.ui.button(label="Batal", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.value = False
        await interaction.response.edit_message(content="Dibatalkan.", view=None)
        self.stop()
