from django.http import HttpResponseForbidden, FileResponse, Http404, HttpResponseRedirect, HttpResponse
from django.contrib.auth.forms import UserCreationForm, AuthenticationForm
from django.contrib.auth.decorators import login_required
from django.contrib.auth import login, logout
from django.shortcuts import render, redirect
from .models import NavSection, ImageLinks
from .models import UserProfile, WorldSlot
from django.utils.text import slugify
from django.http import JsonResponse
from django.contrib import messages
from .forms import SlotUploadForm
from django.conf import settings
from django.db.models import Q
import configparser
import traceback
import zipfile
import requests
import logging
import shutil
import os

# Initialize logger for tracking user actions and errors
logger = logging.getLogger(__name__)


def get_used_slot_count(user):
    """Count how many slots a user has actively used (with ZIP file or URL)."""
    return WorldSlot.objects.filter(
        owner=user
    ).filter(
        Q(zip_file__isnull=False, zip_file__gt='') |
        Q(self_hosted_url__isnull=False, self_hosted_url__gt='')
    ).count()


def get_nav_context():
    """Helper function to get navigation context for templates."""
    return {
        'nav_sections': NavSection.objects.prefetch_related('links').order_by('order')
    }


def auth(request):
    """Display authentication page with login and signup forms."""
    login_form = AuthenticationForm()
    signup_form = UserCreationForm()
    return render(request, 'auth.html', {
        'login_form': login_form,
        'signup_form': signup_form
    })


def signup_view(request):
    """Handle user registration and automatic login."""
    if request.method == 'POST':
        form = UserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            logger.info(f"New user registered: {user.username} (ID: {user.id})")
            return redirect('dashboard')
        else:
            logger.warning(f"Failed signup attempt from {request.META.get('REMOTE_ADDR')}")
    return redirect('homepage')


def login_view(request):
    """Handle user authentication and login."""
    if request.method == 'POST':
        form = AuthenticationForm(data=request.POST)
        if form.is_valid():
            user = form.get_user()
            login(request, user)
            logger.info(f"User logged in: {user.username} (ID: {user.id})")
            return redirect('dashboard')
        else:
            logger.warning(f"Failed login attempt for username: {request.POST.get('username')} from {request.META.get('REMOTE_ADDR')}")
    return redirect('homepage')


def logout_view(request):
    """Handle user logout and session cleanup."""
    username = request.user.username if request.user.is_authenticated else "anonymous"
    logout(request)
    logger.info(f"User logged out: {username}")
    return redirect('homepage')

def get_site_setting(key, default=""):
    """Retrieve a site setting from the DB or fall back to default."""
    try:
        return SiteSetting.objects.get(key=key).value
    except SiteSetting.DoesNotExist:
        return default

@login_required
def dashboard(request):
    """Display user dashboard with world slots or verification message."""
    profile = request.user.userprofile
    nav_sections = NavSection.objects.prefetch_related('links').order_by('order')

    # Show different dashboard for unverified users
    if not profile.is_verified_creator:
        return render(request, 'dashboard_uv.html', {
            'profile': profile,
            'nav_sections': nav_sections
        })

    # Get all world slots for verified creators (both empty and filled)
    all_slots = request.user.worldslot_set.all().order_by('id')
    active_slots = all_slots.filter(
        Q(zip_file__isnull=False, zip_file__gt='') |
        Q(self_hosted_url__isnull=False, self_hosted_url__gt='')
    )
    empty_slots = all_slots.filter(
        world_name__isnull=True,
        zip_file='',
        self_hosted_url=''
    )

    return render(request, 'dashboard.html', {
        'profile': profile,
        'active_slots': active_slots,
        'empty_slots': empty_slots,
        'all_slots': all_slots,
        'nav_sections': nav_sections
    })


@login_required
def upload_to_slot(request, slot_id):
    """Handle updating an existing world slot with new content."""
    # Verify slot ownership
    try:
        slot = WorldSlot.objects.get(id=slot_id, owner=request.user)
    except WorldSlot.DoesNotExist:
        logger.warning(f"User {request.user.id} attempted to access non-existent or unauthorized slot {slot_id}")
        return HttpResponseForbidden("You don't have access to this slot.")

    # Verify creator status
    if not request.user.userprofile.is_verified_creator:
        logger.warning(f"Unverified user {request.user.id} attempted to upload to slot {slot_id}")
        return HttpResponseForbidden("You are not a verified creator.")

    if request.method == 'POST':
        form = SlotUploadForm(request.POST, request.FILES, instance=slot, slot=slot)
        if form.is_valid():
            slot = form.save(commit=False)

            # Ensure only one content type is stored (ZIP or URL, not both)
            if slot.zip_file:
                slot.self_hosted_url = ''
            elif slot.self_hosted_url:
                if slot.zip_file:
                    slot.zip_file.delete(save=False)
                slot.zip_file = None

            slot.save()
            logger.info(f"Slot {slot_id} updated by user {request.user.id}")
            messages.success(request, "World updated successfully!")
            return redirect('dashboard')
        else:
            # Log validation errors and show user-friendly messages
            logger.warning(f"Form validation failed for slot {slot_id} by user {request.user.id}: {form.errors}")
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f"{field}: {error}")
            messages.error(request, "There was a problem with your update.")
            return redirect('dashboard')
    else:
        form = SlotUploadForm(instance=slot, slot=slot)

    return render(request, 'upload_to_slot.html', {
        'slot': slot,
        'form': form
    })


@login_required
def create_slot(request):
    """Fill an existing empty world slot with new content."""
    profile = request.user.userprofile

    # Verify creator status
    if not profile.is_verified_creator:
        logger.warning(f"Unverified user {request.user.id} attempted to create slot")
        return HttpResponseForbidden("You are not a verified creator.")

    # Find an empty slot to fill
    empty_slot = WorldSlot.objects.filter(
        owner=request.user,
        world_name__isnull=True,
        zip_file='',
        self_hosted_url=''
    ).first()

    if not empty_slot:
        logger.warning(f"User {request.user.id} attempted to create slot but no empty slots available")
        return HttpResponseForbidden("You have no available upload slots.")

    if request.method == 'POST':
        form = SlotUploadForm(request.POST, request.FILES, instance=empty_slot, slot=empty_slot)
        
        if form.is_valid():
            slot = form.save(commit=False)
            
            # Ensure world_name is properly slugified
            if slot.world_name:
                original_name = slot.world_name
                slug_name = slugify(original_name)
                if slug_name != original_name:
                    slot.world_name = slug_name

            # Ensure only one content type is stored
            if slot.zip_file:
                slot.self_hosted_url = ''
            elif slot.self_hosted_url:
                slot.zip_file = None

            try:
                slot.save()
                logger.info(f"Empty slot {empty_slot.id} filled by user {request.user.id}: {slot.world_name}")
                messages.success(request, "World slot created successfully!")
                return redirect('dashboard')
            except Exception as e:
                logger.error(f"Error saving slot for user {request.user.id}: {str(e)}")
                messages.error(request, f"Error saving: {str(e)}")
                return redirect('dashboard')
        else:
            # Log validation errors and show user-friendly messages
            logger.warning(f"Form validation failed for new slot by user {request.user.id}: {form.errors}")
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f"{field}: {error}")
            messages.error(request, "There was a problem with your upload.")
            return redirect('dashboard')

    return HttpResponseForbidden("Invalid request.")


def serve_world_zip(request, slug):
    """Serve world download - either redirect to external URL or serve ZIP file."""
    try:
        slot = WorldSlot.objects.get(download_slug=slug)
    except WorldSlot.DoesNotExist:
        logger.warning(f"Download attempt for non-existent slug: {slug}")
        raise Http404("World not found.")

    # Log download attempt for analytics
    logger.info(f"World download: {slug} from {request.META.get('REMOTE_ADDR')}")

    # Redirect to external URL if self-hosted
    if slot.self_hosted_url:
        return HttpResponseRedirect(slot.self_hosted_url)

    # Validate ZIP file exists
    if not slot.zip_file:
        logger.error(f"No zip file for slot {slot.id} ({slug})")
        raise Http404("No zip file associated.")

    zip_path = slot.zip_file.path
    if not os.path.exists(zip_path):
        logger.error(f"ZIP file does not exist: {zip_path}")
        raise Http404("ZIP file does not exist.")

    # Security check: prevent path traversal attacks
    try:
        expected_base = os.path.join(settings.MEDIA_ROOT, f"user_{slot.owner.id}")
        if not os.path.commonpath([zip_path, expected_base]) == expected_base:
            logger.error(f"Path traversal attempt detected: {zip_path}")
            raise Http404("Invalid file path.")
    except ValueError:
        logger.error(f"Path validation failed for: {zip_path}")
        raise Http404("Invalid file path.")

    # Serve the ZIP file as download
    return FileResponse(
        open(zip_path, 'rb'), 
        as_attachment=True, 
        filename=f"{slot.download_slug}.zip"
    )

def serve_world_txt(request, slug):
    """Serve world.ini as a .txt file from inside the ZIP."""
    try:
        slot = WorldSlot.objects.get(download_slug=slug)
    except WorldSlot.DoesNotExist:
        raise Http404("World not found.")

    if not slot.zip_file or not slot.zip_file.name:
        raise Http404("No zip file for this slot.")

    zip_path = slot.zip_file.path
    if not os.path.exists(zip_path):
        raise Http404("ZIP file does not exist.")

    try:
        with zipfile.ZipFile(zip_path, 'r') as zf:
            for file in zf.namelist():
                if file.lower().endswith('/world.ini'):
                    raw_ini = zf.read(file).decode('utf-8')
                    return HttpResponse(raw_ini, content_type="text/plain")
    except Exception:
        raise Http404("Could not extract world.ini")

    raise Http404("world.ini not found in zip.")

@login_required
def delete_slot_zip(request, slot_id):
    """Delete world content from slot, making it empty again."""
    # Verify slot ownership
    try:
        slot = WorldSlot.objects.get(id=slot_id, owner=request.user)
    except WorldSlot.DoesNotExist:
        logger.warning(f"User {request.user.id} attempted to delete non-existent or unauthorized slot {slot_id}")
        return HttpResponseForbidden("You don't have access to this slot.")

    # Verify creator status
    if not request.user.userprofile.is_verified_creator:
        logger.warning(f"Unverified user {request.user.id} attempted to delete slot {slot_id}")
        return HttpResponseForbidden("You are not a verified creator.")

    if request.method == 'POST':
        world_name = slot.world_name
        
        # Delete uploaded ZIP file
        if slot.zip_file and slot.zip_file.name:
            slot.zip_file.delete(save=False)

        # Clear slot data to make it empty again
        slot.world_name = None
        slot.version = ''
        slot.dev_name = ''
        slot.zip_file = None
        slot.self_hosted_url = ''
        slot.download_slug = None
        slot.last_updated = None
        slot.save()

        logger.info(f"Slot content cleared by user {request.user.id}: {world_name} (slot {slot_id})")
        messages.success(request, "World content deleted and slot is now available for reuse.")
        return redirect('dashboard')

    return HttpResponseForbidden("Invalid request.")


def api_world_list(request):
    """API endpoint returning JSON list of all available worlds."""
    slots = WorldSlot.objects.filter(
        Q(zip_file__isnull=False, zip_file__gt='') |
        Q(self_hosted_url__isnull=False, self_hosted_url__gt='')
    ).order_by('world_name')

    data = []
    for slot in slots:
        # Use last_updated if available, otherwise fall back to uploaded_at
        last_updated = (
            slot.last_updated.strftime("%Y-%m-%d") 
            if slot.last_updated 
            else slot.uploaded_at.strftime("%Y-%m-%d")
        )
        
        # Build download URL (external or internal)
        download_url = (
            slot.self_hosted_url
            if slot.self_hosted_url
            else request.build_absolute_uri(f"/worlds/{slot.download_slug}.zip")
        )
        
        data.append({
            'world_name': slot.world_name,
            'version': slot.version,
            'dev_name': slot.dev_name,
            'last_updated': last_updated,
            'download_url': download_url
        })

    return JsonResponse(data, safe=False)

def api_wos_compat(request):
    slots = WorldSlot.objects.filter(
        Q(zip_file__isnull=False, zip_file__gt='') |
        Q(self_hosted_url__isnull=False, self_hosted_url__gt='')
    ).order_by('world_name')

    output = []
    output.append("[Directory]")
    output.append(f"num_worlds={slots.count()}")
    output.append("")

    for i, slot in enumerate(slots, start=1):
        meta = get_world_metadata(slot, request)

        output.append(f"[World{i}]")
        output.append(f"name={meta['name']}")
        output.append(f"version={meta['version']}")
        output.append(f"author={meta['author']}")
        output.append(f"author_email={meta['email']}")
        output.append(f"author_url={meta['home_url']}")
        output.append(f"zip_url={meta['zip_url']}")
        output.append(f"ini_url={meta['ini_url']}")
        output.append(f"wos={meta['wos']}")
        output.append("")

    return HttpResponse("\n".join(output), content_type="text/plain")


def get_world_metadata(slot, request=None):
    """
    Returns metadata dictionary for a given WorldSlot, using the following strategy:
    - If uploaded ZIP exists: extract world.ini
    - If external URL: fetch .txt or .ini from same base path (only for non-cloud links)
    - If all else fails: use database fields
    """
    metadata = {
        "name": slot.world_name or "Unnamed",
        "version": slot.version or "0.0",
        "author": slot.dev_name or "Unknown",
        "zip_url": "",
        "ini_url": "",
        "wos": "A97",
        "email": "",
        "home_url": ""
    }

    def parse_ini(raw):
        config = configparser.ConfigParser()
        config.read_string(raw)
        if 'world' in config:
            section = config['world']
            metadata.update({
                "name": section.get("name", metadata["name"]),
                "version": section.get("version", metadata["version"]),
                "author": section.get("author", metadata["author"]),
                "email": section.get("author_email", ""),
                "home_url": section.get("home_url", ""),
                "wos": section.get("wos", metadata["wos"]),
            })

    if slot.zip_file and slot.zip_file.name:
        metadata["zip_url"] = request.build_absolute_uri(f"/worlds/{slot.download_slug}.zip") if request else ""
        metadata["ini_url"] = request.build_absolute_uri(f"/worlds/{slot.download_slug}.txt") if request else ""

        try:
            with zipfile.ZipFile(slot.zip_file.path, 'r') as zf:
                for file in zf.namelist():
                    if file.lower().endswith('/world.ini'):
                        raw_ini = zf.read(file).decode('utf-8')
                        parse_ini(raw_ini)
                        break
        except Exception:
            pass

    elif slot.self_hosted_url:
        metadata["zip_url"] = slot.self_hosted_url

        if any(x in slot.self_hosted_url for x in ["drive.google.com", "dropbox.com", "mega.nz"]):
            # These can't infer .txt locations, so leave blank
            metadata["ini_url"] = ""
        else:
            base = slot.self_hosted_url.rsplit('.', 1)[0]
            remote_txt_url = base + ".txt"
            remote_ini_url = base + ".ini"
            metadata["ini_url"] = remote_txt_url

            for url in [remote_txt_url, remote_ini_url]:
                try:
                    r = requests.get(url, timeout=5)
                    if r.ok and r.headers.get("Content-Type", "").startswith("text"):
                        parse_ini(r.text)
                        metadata["ini_url"] = url
                        break
                except Exception:
                    continue

    return metadata

def image_links(request):
    from .models import ImageLinks
    img = ImageLinks.get()
    return {
        'navbar_avatar_url': img.avatar,
        'bg_image_url': img.background
    }

def homepage(request):
    links = ImageLinks.get()
    return render(request, 'homepage.html', {
        'nav_sections': NavSection.objects.prefetch_related('links').order_by('order'),
        'bg_image_url': links.background,
        'navbar_avatar_url': links.avatar,
    })

def worlds_index(request):
    """Display the worlds index page."""
    return render(request, 'worlds.html', {
        'nav_sections': NavSection.objects.prefetch_related('links').order_by('order')
    })


def athelias_quest(request):
    """Display the Athelia's Quest specific page."""
    return render(request, 'AtheliasQuest.html', {
        'nav_sections': NavSection.objects.prefetch_related('links').order_by('order')
    })
