from django.db.models.signals import post_save
from django.contrib.auth.models import User
from .storage import OverwriteStorage
from django.utils.text import slugify
from datetime import date, timedelta
from django.dispatch import receiver
from django.db import models
import uuid

# Initialize custom storage for file overwrites
overwrite_storage = OverwriteStorage()


def user_zip_path(instance, filename):
    """Generate upload path for world ZIP files: media/user_<id>/slot_<id>/world.zip"""
    return f"user_{instance.owner.id}/slot_{instance.id}/world.zip"


class UserProfile(models.Model):
    """Extended user profile with creator verification and slot limits."""
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    is_verified_creator = models.BooleanField(default=False)
    max_world_slots = models.IntegerField(default=1)

    def save(self, *args, **kwargs):
        """Ensure the user has exactly max_world_slots empty WorldSlots."""
        super().save(*args, **kwargs)  # Save profile first

        if not self.user_id:
            return

        existing_slots = WorldSlot.objects.filter(owner=self.user)
        current_count = existing_slots.count()
        target_count = self.max_world_slots

        # Remove excess slots (prioritize empty/unused ones first)
        if current_count > target_count:
            # First try to remove empty slots
            empty_slots = existing_slots.filter(world_name__isnull=True).order_by('id')
            slots_to_remove = current_count - target_count
            
            for slot in empty_slots[:slots_to_remove]:
                slot.delete()
                slots_to_remove -= 1
            
            # If we still need to remove more, remove oldest slots with content
            if slots_to_remove > 0:
                remaining_slots = existing_slots.exclude(world_name__isnull=True).order_by('uploaded_at')[:slots_to_remove]
                for slot in remaining_slots:
                    # Clean up file if exists
                    if slot.zip_file:
                        slot.zip_file.delete(save=False)
                    slot.delete()

        # Add new empty slots up to target
        elif current_count < target_count:
            for _ in range(target_count - current_count):
                WorldSlot.objects.create(
                    owner=self.user,
                    world_name=None,  # Use NULL instead of empty string
                    version='',
                    dev_name='',
                    max_file_size_mb=100
                )

    def __str__(self):
        return f"{self.user.username}'s Profile"

class WorldSlot(models.Model):
    """A world upload slot that can contain either a ZIP file or external URL."""
    owner = models.ForeignKey(User, on_delete=models.CASCADE)
    world_name = models.SlugField(
        max_length=100,
        help_text="Unique name used in URLs. Only letters, numbers, dashes or underscores.",
        unique=True,
        null=True,  # Allow NULL for empty slots
        blank=True
    )
    version = models.CharField(max_length=50, blank=True)
    dev_name = models.CharField(max_length=100, blank=True)
    zip_file = models.FileField(
        upload_to=user_zip_path,
        blank=True,
        storage=overwrite_storage
    )
    self_hosted_url = models.URLField(
        blank=True,
        help_text="Optional external link for self-hosted world ZIP"
    )
    max_file_size_mb = models.IntegerField(default=100)
    uploaded_at = models.DateTimeField(auto_now=True)
    last_updated = models.DateField(
        blank=True,
        null=True,
        help_text="Optional manual override for update date. Defaults to upload date."
    )
    download_slug = models.SlugField(max_length=200, unique=True, blank=True, null=True)

    def is_empty(self):
        """Check if this is an empty/unused slot."""
        return not self.world_name and not self.zip_file and not self.self_hosted_url

    def save(self, *args, **kwargs):
        """Generate download slug and set default last_updated date."""
        # Only generate download slug if this slot has content
        if self.world_name:
            # Create download slug from dev_name and world_name
            if self.dev_name and self.world_name:
                self.download_slug = slugify(f"{self.dev_name}_{self.world_name}")
            else:
                self.download_slug = slugify(self.world_name)
            
            # Set default last_updated to today if not specified
            if not self.last_updated:
                self.last_updated = date.today()
        else:
            # Clear download_slug for empty slots
            self.download_slug = None

        super().save(*args, **kwargs)

    def is_self_hosted(self):
        """Check if this world uses external hosting instead of uploaded file."""
        return bool(self.self_hosted_url)

    def __str__(self):
        if self.world_name:
            return f"{self.owner.username} - {self.world_name} v{self.version}"
        else:
            return f"{self.owner.username} - Empty Slot #{self.id}"


class NavSection(models.Model):
    """Top-level navigation sections that can have dropdowns or direct links."""
    title = models.CharField(max_length=50)
    url = models.CharField(
        max_length=200,
        blank=True,
        help_text="Internal or external URL. Leave blank if this section is a dropdown."
    )
    order = models.IntegerField(default=0)

    def __str__(self):
        return self.title


class NavLink(models.Model):
    """Individual navigation links within dropdown sections."""
    section = models.ForeignKey(NavSection, related_name="links", on_delete=models.CASCADE)
    label = models.CharField(max_length=100)
    url = models.CharField(
        max_length=200,
        help_text="Internal or external URL (e.g. /dashboard/ or https://...)"
    )
    order = models.IntegerField(default=0)
    external = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.label} → {self.url}"

class ImageLinks(models.Model):
    background = models.URLField(default='https://i14.servimg.com/u/f14/17/55/69/45/evergr10.jpg')
    avatar = models.URLField(default='https://avatars.githubusercontent.com/u/57301293?v=4')
    def save(self, *a, **kw): self.pk = 1; super().save(*a, **kw)
    @classmethod
    def get(cls): return cls.objects.get_or_create(pk=1)[0]
    def __str__(self): return "Image Links"
    class Meta: verbose_name = verbose_name_plural = "Image Links"

# Signal handlers for automatic user profile creation
@receiver(post_save, sender=User)
def create_user_profile(sender, instance, created, **kwargs):
    """Create a UserProfile when a new User is created."""
    if created:
        UserProfile.objects.create(user=instance)


@receiver(post_save, sender=User)
def save_user_profile(sender, instance, **kwargs):
    """Ensure UserProfile is saved when User is saved."""
    if hasattr(instance, 'userprofile'):
        instance.userprofile.save()
